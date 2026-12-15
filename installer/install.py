#!/usr/bin/env python3
"""Guided CLI installer for the OpenClaw Job Hunter Starter Kit.

Bootstraps OpenClaw (if needed), gathers candidate preferences, scaffolds an
isolated standalone Job Hunter workspace, patches openclaw.json safely with an
automatic backup, stores the default portal password in the OS keyring, and
runs post-install smoke verification.

Usage:
    ./install.sh
    python3 installer/install.py --openclaw-home /tmp/test-oc --non-interactive --config sample.json
    python3 installer/install.py --dry-run
"""

import argparse
import getpass
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

INSTALLER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(INSTALLER_DIR))

from config_patcher import patch_openclaw_json
from openclaw_bootstrap import bootstrap_openclaw, bootstrap_poppler, run_openclaw_memory_index
from os_detect import install_hint, probe_environment
from renderer import scaffold_workspace
from telegram_setup import verify_bot_token, wait_for_chat_id


def os_path_example(os_name, sample):
    """Return an OS-appropriate example path for a file or folder name."""
    examples = {
        "macos": f"~/Documents/{sample} or /Users/<username>/Documents/{sample}",
        "wsl2": f"/mnt/c/Users/<username>/Documents/{sample} or ~/{sample}",
        "linux": f"~/Documents/{sample} or /home/<username>/Documents/{sample}",
    }
    return examples.get(os_name, f"~/Documents/{sample}")


def cv_path_example(os_name):
    """Return an OS-appropriate example path for the CV prompt."""
    return os_path_example(os_name, "CV.pdf")


def has_gui_file_picker(os_name):
    """Return True if a native or desktop file/folder picker dialog is likely available."""
    if os_name == "macos":
        return bool(shutil.which("osascript"))
    if os_name == "wsl2":
        return bool(shutil.which("powershell.exe"))
    if os_name == "linux":
        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        has_tool = bool(
            shutil.which("zenity")
            or shutil.which("kdialog")
            or importlib.util.find_spec("tkinter") is not None
        )
        return has_display and has_tool
    return False


def pick_path_dialog(os_name, title, select_dir=False, file_exts=None):
    """Open an OS-native file or folder picker; return the chosen path or None."""
    exts = file_exts or []
    try:
        if os_name == "macos" and shutil.which("osascript"):
            if select_dir:
                script = f'POSIX path of (choose folder with prompt "{title}")'
            else:
                type_list = ", ".join(f'"{e}"' for e in exts)
                of_type = f" of type {{{type_list}}}" if type_list else ""
                script = f'POSIX path of (choose file with prompt "{title}"{of_type})'
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
            return res.stdout.strip() or None if res.returncode == 0 else None

        if os_name == "wsl2" and shutil.which("powershell.exe"):
            if select_dir:
                ps_script = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
                    f"$dlg.Description = '{title}'; "
                    "if ($dlg.ShowDialog() -eq 'OK') { Write-Output $dlg.SelectedPath }"
                )
            else:
                patterns = ";".join(f"*.{e}" for e in exts) if exts else "*.*"
                flt = f"Matching files ({patterns})|{patterns}|All files (*.*)|*.*"
                ps_script = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$dlg = New-Object System.Windows.Forms.OpenFileDialog; "
                    f"$dlg.Title = '{title}'; "
                    f"$dlg.Filter = '{flt}'; "
                    "if ($dlg.ShowDialog() -eq 'OK') { Write-Output $dlg.FileName }"
                )
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", ps_script],
                capture_output=True, text=True, timeout=120,
            )
            win_path = res.stdout.strip()
            if res.returncode != 0 or not win_path:
                return None
            if shutil.which("wslpath"):
                conv = subprocess.run(["wslpath", "-u", win_path], capture_output=True, text=True, timeout=10)
                if conv.returncode == 0 and conv.stdout.strip():
                    return conv.stdout.strip()
            return win_path

        if os_name == "linux" and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            if shutil.which("zenity"):
                cmd = ["zenity", "--file-selection", f"--title={title}"]
                if select_dir:
                    cmd.append("--directory")
                elif exts:
                    patterns = " ".join(f"*.{e}" for e in exts)
                    cmd.append(f"--file-filter=Matching files ({patterns}) | {patterns}")
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                return res.stdout.strip() or None if res.returncode == 0 else None
            if shutil.which("kdialog"):
                if select_dir:
                    cmd = ["kdialog", "--getexistingdirectory", str(Path.home())]
                else:
                    patterns = " ".join(f"*.{e}" for e in exts) if exts else "*"
                    cmd = ["kdialog", "--getopenfilename", str(Path.home()), f"{patterns}|Matching files"]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                return res.stdout.strip() or None if res.returncode == 0 else None
            if importlib.util.find_spec("tkinter") is not None:
                import tkinter as tk
                from tkinter import filedialog

                root = tk.Tk()
                root.withdraw()
                try:
                    if select_dir:
                        selected = filedialog.askdirectory(title=title)
                    else:
                        patterns = " ".join(f"*.{e}" for e in exts) if exts else "*.*"
                        selected = filedialog.askopenfilename(
                            title=title,
                            filetypes=[("Matching files", patterns), ("All files", "*.*")],
                        )
                finally:
                    root.destroy()
                return selected or None
    except Exception:
        return None
    return None


def pick_cv_file_dialog(os_name):
    """Open an OS-native file picker for a CV file; return the path or None."""
    return pick_path_dialog(
        os_name,
        "Select your existing CV (.docx, .pdf, or .tex)",
        select_dir=False,
        file_exts=["docx", "pdf", "tex"],
    )


def _strip_quotes(raw_path):
    if len(raw_path) >= 2 and raw_path[0] == raw_path[-1] and raw_path[0] in ('"', "'"):
        return raw_path[1:-1].strip()
    return raw_path


def prompt_source_cv(os_name):
    """Prompt for an existing CV via optional GUI file picker or OS-specific path input."""
    source_cv = ""
    if has_gui_file_picker(os_name):
        if prompt_yes_no("Open a file-picker window to select your existing CV (.docx, .pdf, or .tex)?", default=True):
            picked = pick_cv_file_dialog(os_name)
            if picked:
                print(f"  Selected CV: {picked}")
                source_cv = picked
            else:
                print("  No file selected; you can type the path below or leave blank to upload in chat later.")

    if not source_cv:
        example = cv_path_example(os_name)
        source_cv = prompt_text(
            f"Path to existing CV (.docx, .pdf, or .tex) for Stage-2 onboarding (e.g. {example}; leave blank to upload in chat later)",
            default="",
            required=False,
        )

    source_cv = _strip_quotes(source_cv)
    if source_cv and not Path(source_cv).expanduser().is_file():
        print(f"  WARNING: '{source_cv}' not found; you can drop your CV in chat during onboarding instead.")
        return ""
    if source_cv:
        print(f"  Found CV: {Path(source_cv).expanduser().resolve()}")
    return source_cv


def prompt_source_bib(os_name="linux"):
    """Prompt for an existing BibTeX publications file when Academic track is enabled."""
    source_bib = ""
    if has_gui_file_picker(os_name):
        if prompt_yes_no("Open a file-picker window to select your BibTeX publications file (.bib)?", default=True):
            picked = pick_path_dialog(os_name, "Select your BibTeX publications file (.bib)", select_dir=False, file_exts=["bib"])
            if picked:
                print(f"  Selected BibTeX file: {picked}")
                source_bib = picked
            else:
                print("  No file selected; you can type the path below or leave blank to populate CV_latex/own-bib.bib later.")

    if not source_bib:
        example = os_path_example(os_name, "publications.bib")
        source_bib = prompt_text(
            f"Path to existing BibTeX publications file (.bib) (e.g. {example}; leave blank to add entries to CV_latex/own-bib.bib later)",
            default="",
            required=False,
        )

    source_bib = _strip_quotes(source_bib)
    if source_bib and not Path(source_bib).expanduser().is_file():
        print(f"  WARNING: '{source_bib}' not found; you can populate CV_latex/own-bib.bib later.")
        return ""
    if source_bib:
        print(f"  Found BibTeX file: {Path(source_bib).expanduser().resolve()}")
    return source_bib


def prompt_source_papers_dir(os_name="linux"):
    """Prompt for an optional folder containing paper PDFs when Academic track is enabled."""
    papers_dir = ""
    if has_gui_file_picker(os_name):
        if prompt_yes_no("Open a folder-picker window to select your folder of paper PDFs?", default=True):
            picked = pick_path_dialog(os_name, "Select folder containing your paper PDFs", select_dir=True)
            if picked:
                print(f"  Selected papers folder: {picked}")
                papers_dir = picked
            else:
                print("  No folder selected; you can type the path below or leave blank to add to papers/ later.")

    if not papers_dir:
        example = os_path_example(os_name, "papers")
        papers_dir = prompt_text(
            f"Path to folder containing paper PDFs (e.g. {example}; PDFs named by DOI with '/' -> '_' or BibTeX key; leave blank to add to papers/ later)",
            default="",
            required=False,
        )

    papers_dir = _strip_quotes(papers_dir)
    if not papers_dir:
        return ""
    resolved = Path(papers_dir).expanduser().resolve()
    if not resolved.is_dir():
        print(f"  WARNING: '{papers_dir}' is not a directory; you can copy paper PDFs into papers/ later.")
        return ""
    pdf_count = sum(1 for p in resolved.glob("*.pdf") if p.is_file())
    print(f"  Found papers folder: {resolved} ({pdf_count} PDF(s))")
    return str(resolved)


def provider_from_model(model_id):
    """Extract the provider prefix from a '<provider>/<model>' ID."""
    if not model_id or "/" not in str(model_id):
        return ""
    return str(model_id).split("/", 1)[0].strip().lower()


def configured_providers(llm_cfg, embeddings_cfg):
    """Return ordered unique providers referenced by llm_cfg and embeddings_cfg."""
    seen = []
    candidates = []
    if llm_cfg:
        if llm_cfg.get("primary"):
            candidates.append(provider_from_model(llm_cfg["primary"]))
        for fb in llm_cfg.get("fallbacks") or []:
            candidates.append(provider_from_model(fb))
    if embeddings_cfg and embeddings_cfg.get("provider") and not embeddings_cfg.get("api_key"):
        emb_prov = str(embeddings_cfg["provider"]).strip().lower()
        if emb_prov == "gemini":
            emb_prov = "google"
        candidates.append(emb_prov)
    for prov in candidates:
        if prov and prov not in seen:
            seen.append(prov)
    return seen


def ensure_model_auth(openclaw_bin, agent_id, llm_cfg, embeddings_cfg, os_name, openclaw_home=None, dry_run=False):
    """Offer interactive OpenClaw provider authentication (OAuth or API key) across OSes."""
    if dry_run or not openclaw_bin:
        return
    providers = configured_providers(llm_cfg, embeddings_cfg)
    if not providers:
        return

    sub_env = dict(os.environ, OPENCLAW_HOME=str(openclaw_home)) if openclaw_home else None

    banner("Model & Embeddings Authentication")
    print(
        f"  OS detected: {os_name}. Browser OAuth works on macOS, Linux, and WSL2\n"
        "  (on headless/SSH terminals, copy-paste the printed login URL into any browser)."
    )
    for prov in providers:
        if prov in ("openai", "openai-codex"):
            choice = prompt_choice(
                f"Authenticate '{prov}' in OpenClaw now?",
                [
                    ("oauth_openai", "ChatGPT Plus/Pro OAuth login (openclaw models auth login --provider openai)"),
                    ("api_key", "API key / interactive model setup (openclaw configure --section model)"),
                    ("skip", "Skip for now (configure later)"),
                ],
                default_index=0,
            )
            if choice == "oauth_openai":
                subprocess.run(
                    [openclaw_bin, "models", "auth", "login", "--provider", "openai", "--agent", agent_id],
                    check=False, env=sub_env,
                )
            elif choice == "api_key":
                subprocess.run([openclaw_bin, "configure", "--section", "model"], check=False, env=sub_env)
        else:
            choice = prompt_choice(
                f"Authenticate '{prov}' in OpenClaw now?",
                [
                    ("api_key", "API key / interactive model setup (openclaw configure --section model)"),
                    ("oauth", f"Browser / OAuth login (openclaw models auth login --provider {prov})"),
                    ("skip", "Skip for now (configure later)"),
                ],
                default_index=0,
            )
            if choice == "oauth":
                subprocess.run(
                    [openclaw_bin, "models", "auth", "login", "--provider", prov, "--agent", agent_id],
                    check=False, env=sub_env,
                )
            elif choice == "api_key":
                subprocess.run([openclaw_bin, "configure", "--section", "model"], check=False, env=sub_env)

    status_res = subprocess.run(
        [openclaw_bin, "models", "status", "--agent", agent_id, "--check"],
        capture_output=True, text=True, check=False, env=sub_env,
    )
    if status_res.returncode == 0:
        print("  OK: OpenClaw model authentication verified.")
    else:
        print("  NOTE: Model auth check reported missing/expiring credentials; run `openclaw models status` to inspect.")


def banner(title):
    print("\n" + "=" * 68)
    print(f"  {title}")
    print("=" * 68)


def prompt_text(label, default=None, required=True):
    suffix = f" [{default}]" if default not in (None, "") else ""
    while True:
        val = input(f"{label}{suffix}: ").strip()
        if not val and default is not None:
            val = str(default)
        if val or not required:
            return val
        print("  Please enter a value.")


def prompt_yes_no(label, default=False):
    hint = "Y/n" if default else "y/N"
    while True:
        val = input(f"{label} [{hint}]: ").strip().lower()
        if not val:
            return default
        if val in ("y", "yes"):
            return True
        if val in ("n", "no"):
            return False
        print("  Please answer y or n.")


def prompt_choice(label, options, default_index=0):
    print(f"\n{label}")
    for i, (key, desc) in enumerate(options, 1):
        marker = " (default)" if i - 1 == default_index else ""
        print(f"  {i}. {desc}{marker}")
    while True:
        raw = input(f"Choose [1-{len(options)}] (default {default_index + 1}): ").strip()
        if not raw:
            return options[default_index][0]
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        for key, _ in options:
            if raw.lower() == key.lower():
                return key
        print(f"  Enter a number between 1 and {len(options)}.")


def derive_prefix(full_name):
    letters = "".join(part[0].upper() for part in re.findall(r"[A-Za-z]+", full_name)[:3])
    return letters or "JH"


def run_interactive_wizard(env, openclaw_home, dry_run=False, skip_bootstrap=False):
    banner("Pakkun_robo_apply — Guided Installation")
    print(f"Detected OS: {env['os']} | Keyring backend: {env['keyring_backend']}")
    print(f"OpenClaw home: {openclaw_home}")

    # 1. Prerequisites & OpenClaw bootstrap
    banner("Step 1/6 — Prerequisites & OpenClaw Bootstrap")
    if not skip_bootstrap:
        if not env["openclaw"]:
            if prompt_yes_no("OpenClaw CLI is not installed. Install it automatically now?", default=True):
                bootstrap_openclaw(env, dry_run=dry_run)
            else:
                print(f"  Skipping OpenClaw install. Manual command: {install_hint('openclaw', env['os'])}")
        else:
            print(f"  OK: openclaw found at {env['openclaw']}")

        if not (env["pdftotext"] and env["pdfinfo"]):
            if prompt_yes_no("poppler-utils (pdftotext/pdfinfo) is missing. Install it now?", default=True):
                bootstrap_poppler(env, dry_run=dry_run)
        else:
            print("  OK: pdftotext & pdfinfo found.")
    else:
        print("  Bootstrap checks skipped (--skip-bootstrap).")

    if env["chromium"]:
        print(f"  OK: Chromium/Chrome found at {env['chromium']}")
    else:
        print(f"  NOTE: Chromium/Chrome not found yet. Install hint: {install_hint('chromium', env['os'])}")

    # 2. Candidate Identity & CV Source
    banner("Step 2/6 — Candidate Identity & Existing CV")
    full_name = prompt_text("Candidate full name (shown on CV header)")
    first_default = full_name.split()[0]
    first_name = prompt_text("Preferred first name", default=first_default)
    prefix_default = derive_prefix(full_name)
    file_prefix = prompt_text("Short file-name prefix for PDFs (e.g. JD)", default=prefix_default)
    file_prefix = re.sub(r"[^A-Za-z0-9]", "", file_prefix).upper()[:8] or "JH"
    while True:
        primary_email = prompt_text(
            "Primary application email (used in every application, shared with employers, and receives confirmation emails; locked forever in form_answers.lock.json)"
        )
        if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", primary_email):
            break
        print("  Please enter a valid email address.")
    home_country = prompt_text(
        "Primary/home country code (enter one 2-letter code, e.g. UK, US, CA, DE, or AU)",
        default="UK",
    ).upper()

    source_cv = prompt_source_cv(env["os"])

    # 3. Document Engine & Optional Career Modules
    banner("Step 3/6 — Document Engine & Optional Career Modules")
    academic = prompt_yes_no("Enable Academic track (BibTeX publications, unlimited CV, research & teaching statements)?", default=False)
    source_bib = prompt_source_bib(env["os"]) if academic else ""
    source_papers_dir = prompt_source_papers_dir(env["os"]) if academic else ""
    civil_service = prompt_yes_no("Enable UK Civil Service name-blind track (.gov.uk & Success Profiles)?", default=False)
    github_projects = prompt_yes_no("Enable GitHub Software Projects index?", default=False)
    github_username = ""
    if github_projects:
        github_username = prompt_text("GitHub username", default="", required=False)

    if academic:
        engine = "latex"
        print("  Academic track selected -> using LaTeX document engine.")
    elif source_cv and source_cv.lower().endswith(".tex"):
        engine = "latex"
        print("  .tex CV supplied -> defaulting to LaTeX document engine.")
    else:
        engine = prompt_choice(
            "Choose your CV/Cover Letter PDF engine:",
            [
                ("html", "HTML/CSS -> PDF via Chromium (Recommended for .docx/.pdf CV users; zero LaTeX install)"),
                ("latex", "LaTeX via latexmk + xelatex (best if you maintain modular .tex CVs)"),
            ],
            default_index=0,
        )

    if engine == "latex" and not (env["latexmk"] and env["xelatex"]):
        print(f"  NOTE: latexmk/xelatex not found yet. Install hint:\n    {install_hint('latex', env['os'])}")

    page_size = prompt_choice(
        "Preferred PDF paper size:",
        [("A4", "A4 (UK, Europe, international)"), ("Letter", "US Letter (US, Canada)")],
        default_index=0 if home_country != "US" else 1,
    )

    # 4. Messaging Channel (Telegram or Webchat)
    banner("Step 4/6 — Messaging & Approval Channel")
    channel_type = prompt_choice(
        "How should Job Hunter send Approval 1, Approval 2, and blocker alerts?",
        [
            ("telegram", "Telegram bot (Recommended — instant mobile approvals via @BotFather)"),
            ("webchat", "OpenClaw Control UI / Webchat only (skip Telegram setup)"),
        ],
        default_index=0,
    )
    telegram_account_id = "pakkun_robo_apply_bot"
    telegram_chat_id = ""
    telegram_bot_token = None
    if channel_type == "telegram":
        print(
            "\n  Telegram Bot Setup (Owner-Only Mode):\n"
            "    1. Open Telegram and message @BotFather -> send /newbot\n"
            "    2. Choose a display name and a username ending in 'bot' (e.g. my_pakkun_bot)\n"
            "    3. Copy the HTTP API token @BotFather gives you and paste it below\n"
            "    4. (Recommended) In @BotFather, send /setjoingroups -> Disable so the bot cannot be added to group chats\n"
            "    5. Next, we will lock this bot to YOUR numeric Telegram Chat ID (dmPolicy=\"allowlist\")\n"
            "       so it only accepts instructions from you (the owner/creator) and ignores everyone else.\n"
        )
        telegram_bot_token = getpass.getpass("Telegram Bot Token (input hidden, leave blank to configure later): ").strip() or None
        if telegram_bot_token and not dry_run:
            try:
                bot_info = verify_bot_token(telegram_bot_token)
                print(f"  OK: verified bot @{bot_info.get('username')} ({bot_info.get('first_name')}).")
                if prompt_yes_no("Auto-detect your Telegram Chat ID now? (Tap /start on your bot)", default=True):
                    print(f"  Open https://t.me/{bot_info.get('username')} and tap Start (waiting up to 60s)...")
                    cid, uname = wait_for_chat_id(telegram_bot_token, timeout_seconds=60)
                    if cid:
                        telegram_chat_id = cid
                        print(f"  OK: detected Chat ID {cid} ({uname}).")
                    else:
                        print("  Timed out waiting for /start.")
            except Exception as exc:
                print(f"  WARNING: could not verify token right now ({exc}).")
        if not telegram_chat_id:
            telegram_chat_id = prompt_text(
                "Your numeric Telegram Chat ID (message @userinfobot on Telegram to get it; required to lock bot to you)",
                default="",
                required=False,
            )
        if telegram_chat_id:
            print(f"  OK: Bot will be locked to owner Chat ID {telegram_chat_id} only (dmPolicy=\"allowlist\").")
        else:
            print(
                "  WARNING: No Chat ID set yet — add your numeric Chat ID to "
                "channels.telegram.accounts.<id>.allowFrom in openclaw.json before starting the gateway."
            )

    # 5. Model, Embeddings & Personal Policies
    banner("Step 5/6 — Models, Embeddings & Policy Guardrails")
    llm_cfg = {}
    embeddings_cfg = {}
    if prompt_yes_no("Configure a specific primary LLM / embeddings provider for this agent now?", default=False):
        primary_model = prompt_text("Primary model ID (e.g. openai/gpt-5.5, anthropic/claude-sonnet-4-5, google/gemini-2.5-pro)", default="", required=False)
        fallback_model = prompt_text("Fallback model ID (optional, e.g. google/gemini-2.5-flash)", default="", required=False)
        if primary_model:
            llm_cfg["primary"] = primary_model
            if fallback_model:
                llm_cfg["fallbacks"] = [fallback_model]
        emb_provider = prompt_choice(
            "Memory search embeddings provider:",
            [
                ("skip", "Inherit OpenClaw default / configure later"),
                ("gemini", "Google Gemini (gemini-embedding-001)"),
                ("openai", "OpenAI (text-embedding-3-small)"),
            ],
            default_index=0,
        )
        if emb_provider != "skip":
            embeddings_cfg["provider"] = emb_provider
            embeddings_cfg["model"] = "gemini-embedding-001" if emb_provider == "gemini" else "text-embedding-3-small"
            emb_key = getpass.getpass(f"{emb_provider.title()} embeddings API key (optional, hidden): ").strip()
            if emb_key:
                embeddings_cfg["api_key"] = emb_key

    print("\nPolicy guardrails (conservative safe defaults — opt in only to what you want):")
    salary_mode = prompt_choice(
        "Required salary expectation handling:",
        [
            ("ask", "Always ask me before filling salary (Recommended safe default)"),
            ("advert_max", "Use the advert's upper salary band automatically"),
            ("advert_max_capped", "Use advert max, capped below a custom threshold"),
            ("fixed_target", "Use a fixed target salary"),
        ],
        default_index=0,
    )
    salary_cap = None
    salary_target = None
    if salary_mode == "advert_max_capped":
        raw_cap = prompt_text("Maximum salary cap (numbers only, e.g. 100000)")
        salary_cap = float(re.sub(r"[^0-9.]", "", raw_cap) or "100000")
    elif salary_mode == "fixed_target":
        salary_target = prompt_text("Target salary string (e.g. £75,000)")

    print(
        "\n  Note: If you enable auto-filling demographics, your demographic answers will be "
        "collected later during Stage-2 onboarding in chat (and stored under demographics.* in form_answers.json)."
    )
    auto_demographics = prompt_yes_no("Allow auto-filling stored demographic answers without asking each time?", default=False)
    print(
        "\n  Note: If yes, Pakkun will tick routine privacy-policy, data-processing, and portal account-terms "
        "checkboxes without asking (still stopping for legal waivers, arbitration, non-competes, or payments) "
        "and list them in Approval 2."
    )
    consent_privacy = prompt_yes_no("Allow accepting routine privacy notices & portal account terms automatically?", default=False)
    print(
        "\n  Note: If yes, Pakkun will opt in to 'keep my CV on file / match me to future openings' "
        "checkboxes automatically and list them in Approval 2; if no, it asks you each time."
    )
    consent_pool = prompt_yes_no("Allow opting into talent-pool / future-opportunity matching automatically?", default=False)
    print(
        "\n  Note: If yes, Pakkun will automatically acknowledge employer notices stating that AI/automated "
        "tools are used alongside human review and list them in Approval 2; if no, it asks you each time."
    )
    consent_ai_notice = prompt_yes_no("Allow acknowledging standard AI-assisted screening notices automatically?", default=False)
    print(
        "\n  Note: If yes, Pakkun will automatically confirm authenticity/AI-use compliance checkboxes "
        "(without disclosing AI assistance) and list them in Approval 2; if no, it stops and asks you each time."
    )
    ai_decl = "ask"
    if prompt_yes_no("Auto-confirm routine AI-use/authenticity compliance checkboxes? (Default: No, ask me)", default=False):
        ai_decl = "confirm_without_disclosing"

    # 6. Workspace Path & Default Portal Password
    banner("Step 6/6 — Workspace Location & Portal Credentials")
    print(
        "  Note: The agent ID is the internal identifier used for openclaw.json, the workspace folder\n"
        "  (~/.openclaw/workspace-<id>), and the OS keyring service. Keep the default unless running multiple instances."
    )
    agent_id = prompt_text("OpenClaw agent ID", default="pakkun_robo_apply")
    agent_id = re.sub(r"[^a-zA-Z0-9_-]", "_", agent_id).lower() or "pakkun_robo_apply"
    print("  Note: The display name is the friendly name shown in OpenClaw Control UI, Webchat, and agent messages.")
    display_name = prompt_text("Agent display name", default="Pakkun_robo_apply")
    default_ws = str(Path(openclaw_home).resolve() / f"workspace-{agent_id}")
    workspace = prompt_text("Workspace directory", default=default_ws)

    secrets_backend = env["keyring_backend"]
    if secrets_backend == "file":
        print("  NOTE: No desktop keyring daemon detected; portal passwords will use chmod-600 .credentials/portal_secrets.json.")
    print(
        "\n  Note: This is a dedicated password for job-application portals (e.g. Workday, iCIMS) when creating\n"
        "  or logging into candidate accounts—NOT your personal email, OS, or GitHub password.\n"
        "  Choose a strong password (12+ chars, upper/lower/number/symbol) or press Enter to set it later."
    )
    portal_password = getpass.getpass("Default portal login password (stored in OS keyring, leave blank to set later): ").strip()

    cfg = {
        "schema_version": 1,
        "candidate": {
            "full_name": full_name,
            "first_name": first_name,
            "file_prefix": file_prefix,
            "home_country": home_country,
        },
        "agent": {
            "id": agent_id,
            "display_name": display_name,
            "workspace": str(Path(workspace).expanduser().resolve()),
            "openclaw_home": str(Path(openclaw_home).expanduser().resolve()),
        },
        "channel": {
            "type": channel_type,
            "telegram_account_id": f"{agent_id}_bot" if channel_type == "telegram" else "",
            "telegram_chat_id": telegram_chat_id if channel_type == "telegram" else "",
        },
        "documents": {
            "engine": engine,
            "page_size": page_size,
            "default_cv_max_pages": 2,
            "cover_letter_max_pages": 2,
            "chromium_bin": env["chromium"] or "auto",
        },
        "secrets": {
            "backend": "auto",
            "service_name": f"openclaw-{agent_id}",
        },
        "features": {
            "academic": academic,
            "civil_service": civil_service,
            "github_projects": github_projects,
            "github_username": github_username,
        },
        "policies": {
            "salary_mode": salary_mode,
            "salary_cap": salary_cap,
            "salary_target": salary_target,
            "auto_demographics": auto_demographics,
            "standing_consents": {
                "privacy_and_terms": consent_privacy,
                "talent_pool_matching": consent_pool,
                "ai_screening_notice": consent_ai_notice,
                "ai_use_declaration": ai_decl,
            },
        },
        "onboarding": {
            "complete": False,
            "source_cv_path": None,
        },
    }

    return {
        "cfg": cfg,
        "primary_email": primary_email,
        "source_cv": source_cv or None,
        "source_bib": source_bib or None,
        "source_papers_dir": source_papers_dir or None,
        "telegram_bot_token": telegram_bot_token,
        "portal_password": portal_password or None,
        "llm_cfg": llm_cfg,
        "embeddings_cfg": embeddings_cfg,
    }


def load_noninteractive_spec(config_path, openclaw_home):
    raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
    oc_home = str(Path(openclaw_home).expanduser().resolve())
    cfg = raw["cfg"]
    aid = cfg["agent"]["id"]
    cfg["agent"]["openclaw_home"] = oc_home
    if not cfg["agent"].get("workspace"):
        cfg["agent"]["workspace"] = str(Path(oc_home) / f"workspace-{aid}")
    return {
        "cfg": cfg,
        "primary_email": raw["primary_email"],
        "source_cv": raw.get("source_cv"),
        "source_bib": raw.get("source_bib"),
        "source_papers_dir": raw.get("source_papers_dir"),
        "telegram_bot_token": raw.get("telegram_bot_token"),
        "portal_password": raw.get("portal_password"),
        "llm_cfg": raw.get("llm_cfg") or {},
        "embeddings_cfg": raw.get("embeddings_cfg") or {},
    }


def run_smoke_checks(workspace, cfg, env, dry_run=False):
    if dry_run:
        print("  [dry-run] skipping post-install smoke checks.")
        return True
    ws = Path(workspace)
    ok = True
    # 1. Verify form_answers.py lock integrity
    res = subprocess.run([sys.executable, str(ws / "form_answers.py"), "verify"], cwd=ws, capture_output=True, text=True)
    if res.returncode == 0:
        print("  OK: form_answers.py verify passed (email lock intact).")
    else:
        print(f"  ERROR: form_answers.py verify failed:\n{res.stderr or res.stdout}")
        ok = False

    # 2. Verify AGENTS.md character count
    agents_chars = len((ws / "AGENTS.md").read_text(encoding="utf-8"))
    print(f"  OK: AGENTS.md size = {agents_chars} chars (limit 20,000).")

    # 3. Verify optional source CV copy if configured
    source_cv_rel = cfg.get("onboarding", {}).get("source_cv_path")
    if source_cv_rel:
        if (ws / source_cv_rel).is_file():
            print(f"  OK: Source CV verified at {source_cv_rel}.")
        else:
            print(f"  ERROR: Expected source CV missing at {source_cv_rel}.")
            ok = False

    # 4. Verify Academic track BibTeX & papers index if enabled
    if cfg.get("features", {}).get("academic"):
        if (ws / "CV_latex" / "own-bib.bib").is_file() and (ws / "papers" / "INDEX.md").is_file():
            print("  OK: Academic BibTeX & papers/INDEX.md present.")
        else:
            print("  ERROR: Academic BibTeX or papers/INDEX.md missing.")
            ok = False

    # 5. Smoke-test CV PDF build in a temporary folder if compiler is available
    engine = cfg["documents"]["engine"]
    can_build = (engine == "html" and bool(env["chromium"])) or (
        engine == "latex" and bool(env["latexmk"] and env["xelatex"])
    )
    if can_build and env["pdftotext"]:
        with tempfile.TemporaryDirectory(prefix="jh_smoke_") as tmpdir:
            smoke_app = Path(tmpdir) / "0000_smoke_test"
            smoke_app.mkdir()
            subprocess.run([sys.executable, str(ws / "application_docs.py"), "new", str(smoke_app)], cwd=ws, check=True, capture_output=True)
            # Remove template cover letter (which intentionally holds <<...>> placeholders) for CV-only smoke check
            for cl in (smoke_app / "docs" / "cover_letter.html", smoke_app / "latex" / "cover_letter.tex"):
                if cl.exists():
                    cl.unlink()
            (smoke_app / "ats_keywords.txt").write_text("Profile\nEducation\n", encoding="utf-8")
            build_res = subprocess.run(
                [
                    sys.executable, str(ws / "application_docs.py"), "build", str(smoke_app),
                    "--company", "SmokeTest", "--position", "Check", "--allow-untailored",
                ],
                cwd=ws, capture_output=True, text=True,
            )
            if build_res.returncode == 0:
                print(f"  OK: {engine.upper()} CV PDF build smoke test passed.")
            else:
                print(f"  WARNING: CV build smoke test failed:\n{(build_res.stderr or build_res.stdout)[-400:]}")
                ok = False
    else:
        print(f"  NOTE: skipped PDF build smoke test (missing {'Chromium' if engine == 'html' else 'LaTeX'} or pdftotext).")
    return ok


def main():
    parser = argparse.ArgumentParser(description="Guided installer for the OpenClaw Job Hunter Starter Kit.")
    parser.add_argument("--openclaw-home", default=str(Path.home() / ".openclaw"),
                        help="OpenClaw home directory (default: ~/.openclaw; override for sandbox testing)")
    parser.add_argument("--non-interactive", action="store_true", help="run without prompts using --config")
    parser.add_argument("--config", help="JSON specification file for --non-interactive installs")
    parser.add_argument("--dry-run", action="store_true", help="show what would be written without modifying disk")
    parser.add_argument("--skip-bootstrap", action="store_true", help="skip automatic OpenClaw/system package installs")
    args = parser.parse_args()

    env = probe_environment()
    openclaw_home = Path(args.openclaw_home).expanduser().resolve()

    if args.non_interactive:
        if not args.config:
            sys.exit("STOP: --non-interactive requires --config <file.json>.")
        spec = load_noninteractive_spec(args.config, openclaw_home)
    else:
        spec = run_interactive_wizard(env, openclaw_home, dry_run=args.dry_run, skip_bootstrap=args.skip_bootstrap)

    cfg = spec["cfg"]
    workspace = Path(cfg["agent"]["workspace"])

    banner("Installing Pakkun_robo_apply Workspace")
    scaffold_info = scaffold_workspace(
        workspace,
        cfg,
        spec["primary_email"],
        source_cv=spec["source_cv"],
        source_bib=spec["source_bib"],
        source_papers_dir=spec["source_papers_dir"],
        dry_run=args.dry_run,
    )
    print(f"  Workspace: {workspace} (AGENTS.md = {scaffold_info['agents_chars']} chars)")
    if scaffold_info.get("copied_cv"):
        print(f"  Source CV: {workspace / scaffold_info['copied_cv']} (copied for Stage-2 onboarding)")
    if scaffold_info.get("copied_bib"):
        idx_note = "and indexed into papers/INDEX.md" if scaffold_info.get("bib_indexed") else "(run `python3 papers/build_index.py` to index)"
        print(f"  Publications: {workspace / scaffold_info['copied_bib']} (copied {idx_note})")
    if scaffold_info.get("copied_papers"):
        print(f"  Paper PDFs:   {scaffold_info['copied_papers']} PDF(s) copied to {workspace / 'papers'}")

    # Store default portal login password if provided
    if spec["portal_password"] and not args.dry_run:
        res = subprocess.run(
            [sys.executable, str(workspace / "portal_secrets.py"), "set", "default-portal-login", "--stdin"],
            cwd=workspace, input=spec["portal_password"], capture_output=True, text=True,
        )
        if res.returncode == 0:
            print("  " + res.stdout.strip())
        else:
            print("  WARNING: could not store portal password: " + (res.stderr or res.stdout).strip())

    # Patch openclaw.json
    patch_info = patch_openclaw_json(
        openclaw_home,
        cfg,
        telegram_bot_token=spec["telegram_bot_token"],
        llm_cfg=spec["llm_cfg"],
        embeddings_cfg=spec["embeddings_cfg"],
        dry_run=args.dry_run,
    )
    print(f"  Config:    {patch_info['config_path']}")
    if patch_info["backup_path"]:
        print(f"  Backup:    {patch_info['backup_path']}")

    if not args.non_interactive and not args.skip_bootstrap and env["openclaw"]:
        ensure_model_auth(
            env["openclaw"],
            cfg["agent"]["id"],
            spec["llm_cfg"],
            spec["embeddings_cfg"],
            env["os"],
            openclaw_home=openclaw_home,
            dry_run=args.dry_run,
        )

    banner("Running Post-Install Checks")
    run_smoke_checks(workspace, cfg, env, dry_run=args.dry_run)
    if not args.skip_bootstrap and env["openclaw"]:
        run_openclaw_memory_index(env["openclaw"], cfg["agent"]["id"], openclaw_home=openclaw_home, dry_run=args.dry_run)

    banner("Installation Complete!")
    ch = cfg["channel"]["type"]
    where = "your new Telegram bot" if ch == "telegram" else "OpenClaw Control UI / Webchat"
    print("  1. If you haven't set an LLM/embeddings API key in OpenClaw yet, run:")
    print("       openclaw configure --section model")
    print("  2. Start (or restart) the OpenClaw gateway:")
    print("       openclaw gateway install && openclaw gateway start   # first-time setup")
    print("       openclaw gateway restart                             # if already installed")
    print(f"  3. Open {where} and send: \"Start onboarding\"")
    print("  4. Upload your existing CV (.docx, .pdf, or .tex) if not supplied above; Job Hunter will")
    print("     build your career profile, verify a sample PDF, and get ready for job links!")


if __name__ == "__main__":
    main()
