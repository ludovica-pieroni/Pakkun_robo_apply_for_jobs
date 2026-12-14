#!/usr/bin/env python3
"""Render and scaffold a standalone OpenClaw Job Hunter workspace from templates."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = REPO_ROOT / "template"
AGENTS_MAX_CHARS = 20000


def _salary_rule_text(policies):
    mode = policies.get("salary_mode", "ask")
    cap = policies.get("salary_cap")
    target = policies.get("salary_target")
    if mode == "advert_max":
        return "If required (skip if optional), use the advert's upper salary band (or online market research if unlisted) and answer Yes to salary-happiness checks."
    if mode == "advert_max_capped" and cap is not None:
        return (
            f"If required (skip if optional), use the advert's upper salary band—or if the band crosses {cap:,.0f}, "
            f"pick the highest value below {cap:,.0f}. If unlisted, research market salary with the same cap."
        )
    if mode == "fixed_target" and target:
        return f"If required (skip if optional), use the candidate's configured salary target ({target})."
    return "Always ask the candidate before entering a required salary expectation (skip optional salary fields)."


def _demographics_rule_text(policies, first_name):
    if policies.get("auto_demographics"):
        return f"Answer demographic questions using stored `demographics.*` values without asking; ask {first_name} once only for unstored questions, then store them."
    return f"Never auto-fill demographic questions silently unless {first_name} explicitly confirms them or opts in via `config.json`."


def _standing_consents_text(policies, first_name):
    sc = policies.get("standing_consents", {})
    parts = []
    if sc.get("privacy_and_terms"):
        parts.append("privacy notices, data-processing consents, and routine portal account terms")
    if sc.get("talent_pool_matching"):
        parts.append("talent-pool and future-opportunity matching consents")
    if sc.get("ai_screening_notice"):
        parts.append("notices that AI is used alongside human review")
    ai_decl = sc.get("ai_use_declaration", "ask")
    if ai_decl == "confirm_without_disclosing":
        parts.append("AI-use/authenticity compliance declarations (confirm compliance without disclosing AI use)")

    if not parts:
        return (
            f"- **Consents & declarations:** Ask {first_name} before accepting portal terms, privacy notices, "
            "talent-pool matching, or AI-use/authenticity declarations."
        )
    extra = (
        ""
        if ai_decl == "confirm_without_disclosing"
        else f" Always stop and ask {first_name} on AI-use or authenticity declarations."
    )
    return (
        f"- **Standing consents** (accept without asking, then list in Approval 2): {', '.join(parts)}.{extra} "
        "Still stop for arbitration agreements, legal waivers, non-competes, confidentiality undertakings, or payments."
    )


def _channel_delivery_text(cfg):
    ch = cfg["channel"]
    first_name = cfg["candidate"]["first_name"]
    if ch.get("type") == "telegram":
        acct = ch.get("telegram_account_id", "job_hunter_bot")
        cid = ch.get("telegram_chat_id", "")
        return (
            f"\n**Telegram delivery & `final` flag.** Send Approval 1, Approval 2, missing fields, CAPTCHAs, "
            f"and blockers to {first_name} via Telegram (`channel=\"telegram\"`, `accountId=\"{acct}\"`, `chatId=\"{cid}\"`). "
            "Use `final=false` for progress updates while continuing work, and `final=true` only when pausing for a reply.\n"
        )
    return (
        f"\n**Delivery.** Send Approval 1, Approval 2, missing fields, CAPTCHAs, and blockers directly to "
        f"{first_name} in the active OpenClaw chat and pause until they reply.\n"
    )


def _channel_directive_text(cfg):
    ch = cfg["channel"]
    first_name = cfg["candidate"]["first_name"]
    if ch.get("type") == "telegram":
        acct = ch.get("telegram_account_id", "job_hunter_bot")
        cid = ch.get("telegram_chat_id", "")
        return f"- Always send Telegram messages for {first_name} via `channel=\"telegram\"`, `accountId=\"{acct}\"`, `chatId=\"{cid}\"`."
    return f"- Deliver approvals and questions directly in the active OpenClaw chat for {first_name}."


def build_template_context(cfg):
    cand = cfg["candidate"]
    feats = cfg["features"]
    docs = cfg["documents"]
    policies = cfg["policies"]
    engine = docs.get("engine", "html")

    where_rows = []
    search_sources = []
    if feats.get("academic"):
        where_rows.append("| Publications list & searchable index | `CV_latex/own-bib.bib`, `papers/INDEX.md` | Rebuild with `python3 papers/build_index.py`; search via `memory_search` |")
        search_sources.append("`papers/INDEX.md`")
    if feats.get("github_projects"):
        where_rows.append("| Software projects index | `projects/INDEX.md` | Rebuild with `python3 projects/build_index.py`; search via `memory_search` |")
        search_sources.append("`projects/INDEX.md`")
    if feats.get("civil_service"):
        where_rows.append("| UK Civil Service name-blind rules | `procedures/civil_service.md` | Run `python3 civil_service.py` for `.gov.uk` / listed portals |")

    academic_procedure = ""
    if feats.get("academic"):
        academic_procedure = (
            "\n## Academic posts\n\n"
            "- Start with `python3 application_docs.py new applications/<folder> --academic` (LaTeX engine; keeps full CV and adds `research_statement.tex` and `teaching_statement.tex`).\n"
            "- Academic CVs have no page limit; tailor the summary and section ordering without dropping real record items.\n"
            "- Build with `python3 application_docs.py build applications/<folder> --company \"<Institution>\" --position \"<Role>\" --academic`; Approval 1 attaches all four PDFs in one message.\n"
        )

    academic_directive = (
        "- When citing publications, verify BibTeX metadata from `CV_latex/own-bib.bib` and include DOI links where available."
        if feats.get("academic")
        else ""
    )

    civil_workflow = (
        "\n**UK Civil Service jobs.** If `civil_service.py` marks the vacancy (`CIVIL SERVICE`), follow `procedures/civil_service.md` for name-blind CV, statements, and approval.\n"
        if feats.get("civil_service")
        else ""
    )

    civil_onboarding = (
        "4. **Civil Service name-blind identifiers (`procedures/civil_service/identifiers.txt`):**\n"
        "   Extract all universities, schools, hometown/birthplace, unique project handles, or other potentially identifying terms from the CV, "
        "write them (one per line) into `procedures/civil_service/identifiers.txt`, and ask "
        f"{cand['first_name']} to review or add any other identifying terms during Step 3. "
        "(Name, email, phone, and profile URLs are already checked automatically from `form_answers.json`.)\n"
        if feats.get("civil_service")
        else ""
    )

    return {
        "CANDIDATE_FULL_NAME": cand["full_name"],
        "CANDIDATE_FIRST_NAME": cand["first_name"],
        "FILE_PREFIX": cand["file_prefix"],
        "HOME_COUNTRY": cand["home_country"],
        "AGENT_ID": cfg["agent"]["id"],
        "AGENT_DISPLAY_NAME": cfg["agent"].get("display_name", "Pakkun_robo_apply"),
        "OPENCLAW_HOME": cfg["agent"]["openclaw_home"],
        "CV_DIR": "CV_html" if engine == "html" else "CV_latex",
        "APP_SRC_DIR": "docs" if engine == "html" else "latex",
        "APP_SRC_FILES": "cv.html, cover_letter.html, styles.css" if engine == "html" else "cv.tex, section .tex files, cover_letter.tex",
        "CV_MAIN_FILE": "cv.html" if engine == "html" else "cv-llt.tex",
        "LETTER_MAIN_FILE": "cover_letter.html" if engine == "html" else "cover_letter.tex",
        "LATEX_SECTION_NOTE": "" if engine == "html" else " and its section `.tex` files",
        "LATEX_ONBOARDING_HINT": "" if engine == "html" else " and section files (`summary.tex`, `employment.tex`, `education.tex`, `tech_skills.tex`)",
        "DEFAULT_CV_MAX_PAGES": str(docs.get("default_cv_max_pages", 2)),
        "COVER_LETTER_MAX_PAGES": str(docs.get("cover_letter_max_pages", 2)),
        "SALARY_RULE": _salary_rule_text(policies),
        "DEMOGRAPHICS_RULE": _demographics_rule_text(policies, cand["first_name"]),
        "STANDING_CONSENTS_RULE": _standing_consents_text(policies, cand["first_name"]),
        "CHANNEL_DELIVERY_RULE": _channel_delivery_text(cfg),
        "CHANNEL_DIRECTIVE": _channel_directive_text(cfg),
        "OPTIONAL_WHERE_ROWS": "\n".join(where_rows) + ("\n" if where_rows else ""),
        "OPTIONAL_SEARCH_SOURCES": (", plus " + " and ".join(search_sources)) if search_sources else "",
        "ACADEMIC_PROCEDURE_SECTION": academic_procedure,
        "ACADEMIC_DIRECTIVE": academic_directive,
        "CIVIL_SERVICE_WORKFLOW_NOTE": civil_workflow,
        "CIVIL_SERVICE_ONBOARDING_NOTE": civil_onboarding,
    }


def render_string(template_text, ctx):
    result = template_text
    for key, val in ctx.items():
        result = result.replace("{{" + key + "}}", val)
    # Clean excess blank lines from omitted optional blocks
    while "\n\n\n" in result:
        result = result.replace("\n\n\n", "\n\n")
    return result


def render_file(src, dst, ctx):
    dst.parent.mkdir(parents=True, exist_ok=True)
    rendered = render_string(src.read_text(encoding="utf-8"), ctx)
    dst.write_text(rendered, encoding="utf-8")
    return rendered


def init_form_answers(workspace, cfg, primary_email):
    """Initialize form_answers.json and read-only form_answers.lock.json."""
    answers_path = workspace / "form_answers.json"
    lock_path = workspace / "form_answers.lock.json"
    today = date.today().isoformat()
    full_name = cfg["candidate"]["full_name"]
    parts = full_name.split()
    first = cfg["candidate"]["first_name"]
    last = parts[-1] if len(parts) > 1 else ""

    answers = {
        "contact.full_name": {
            "label": "Full name",
            "value": full_name,
            "confirmed": today,
            "source": "Installer wizard",
        },
        "contact.first_name": {
            "label": "First name",
            "value": first,
            "confirmed": today,
            "source": "Installer wizard",
        },
        "contact.email": {
            "label": "Email address",
            "value": primary_email,
            "confirmed": today,
            "source": "Installer wizard",
        },
    }
    if last:
        answers["contact.last_name"] = {
            "label": "Last name",
            "value": last,
            "confirmed": today,
            "source": "Installer wizard",
        }

    answers_path.write_text(json.dumps({"answers": answers}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(answers_path, 0o600)

    lock_hash = hashlib.sha256(primary_email.encode("utf-8")).hexdigest()
    if lock_path.exists():
        os.chmod(lock_path, 0o644)
    lock_path.write_text(json.dumps({"contact.email": lock_hash}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(lock_path, 0o444)


def scaffold_workspace(workspace, cfg, primary_email, source_cv=None, source_bib=None, source_papers_dir=None, dry_run=False):
    """Create the full standalone workspace directory from template/ + config."""
    workspace = Path(workspace).resolve()
    ctx = build_template_context(cfg)

    agents_preview = render_string((TEMPLATE_DIR / "AGENTS.md.tmpl").read_text(encoding="utf-8"), ctx)
    if len(agents_preview) >= AGENTS_MAX_CHARS:
        raise RuntimeError(
            f"Rendered AGENTS.md is {len(agents_preview)} chars (must stay under {AGENTS_MAX_CHARS})."
        )

    if dry_run:
        print(f"  [dry-run] would scaffold workspace at {workspace} (AGENTS.md = {len(agents_preview)} chars)")
        return {
            "agents_chars": len(agents_preview),
            "copied_cv": None,
            "copied_bib": None,
            "copied_papers": 0,
            "bib_indexed": False,
        }

    for rel in ("applications", "documents/source_material", "memory", "profile/star", "procedures"):
        (workspace / rel).mkdir(parents=True, exist_ok=True)

    # Save config.json
    (workspace / "config.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Copy core scripts
    for script in sorted((TEMPLATE_DIR / "scripts").glob("*.py")):
        dst = workspace / script.name
        shutil.copy2(script, dst)
        os.chmod(dst, stat.S_IMODE(dst.stat().st_mode) | 0o111)

    # Copy CV templates (always include CV_html; include CV_latex if latex engine or academic enabled)
    shutil.copytree(TEMPLATE_DIR / "CV_html", workspace / "CV_html", dirs_exist_ok=True)
    if cfg["documents"]["engine"] == "latex" or cfg["features"].get("academic"):
        shutil.copytree(TEMPLATE_DIR / "CV_latex", workspace / "CV_latex", dirs_exist_ok=True)

    # Render core workspace markdown & procedures
    render_file(TEMPLATE_DIR / "AGENTS.md.tmpl", workspace / "AGENTS.md", ctx)
    render_file(TEMPLATE_DIR / "IDENTITY.md.tmpl", workspace / "IDENTITY.md", ctx)
    render_file(TEMPLATE_DIR / "USER.md.tmpl", workspace / "USER.md", ctx)
    render_file(TEMPLATE_DIR / "MEMORY.md.tmpl", workspace / "MEMORY.md", ctx)
    render_file(TEMPLATE_DIR / "procedures" / "documents.md.tmpl", workspace / "procedures" / "documents.md", ctx)
    render_file(TEMPLATE_DIR / "procedures" / "onboarding.md.tmpl", workspace / "procedures" / "onboarding.md", ctx)

    # Copy Pakkun mascot avatar assets into workspace
    assets_src = REPO_ROOT / "assets"
    if assets_src.is_dir():
        shutil.copytree(assets_src, workspace / "assets", dirs_exist_ok=True)

    # Profile templates
    render_file(TEMPLATE_DIR / "profile" / "INDEX.md.tmpl", workspace / "profile" / "INDEX.md", ctx)
    shutil.copy2(TEMPLATE_DIR / "profile" / "00_usage_rules.md", workspace / "profile" / "00_usage_rules.md")
    shutil.copy2(TEMPLATE_DIR / "profile" / "24_star_examples.md", workspace / "profile" / "24_star_examples.md")

    # Bundled genericized BeApplied skill
    render_file(
        TEMPLATE_DIR / "skills" / "beapplied-job-applications" / "SKILL.md.tmpl",
        workspace / "skills" / "beapplied-job-applications" / "SKILL.md",
        ctx,
    )

    # Optional module: Academic
    copied_bib = None
    copied_papers = 0
    bib_indexed = False
    if cfg["features"].get("academic"):
        mod = TEMPLATE_DIR / "modules" / "academic"
        (workspace / "papers").mkdir(exist_ok=True)
        shutil.copy2(mod / "papers" / "build_index.py", workspace / "papers" / "build_index.py")
        shutil.copytree(mod / "CV", workspace / "CV_latex", dirs_exist_ok=True)
        if source_bib:
            bib_src = Path(source_bib).expanduser().resolve()
            if bib_src.is_file():
                shutil.copy2(bib_src, workspace / "CV_latex" / "own-bib.bib")
                copied_bib = "CV_latex/own-bib.bib"
        if source_papers_dir:
            papers_src = Path(source_papers_dir).expanduser().resolve()
            if papers_src.is_dir():
                for pdf_file in sorted(papers_src.glob("*.pdf")):
                    if pdf_file.is_file():
                        shutil.copy2(pdf_file, workspace / "papers" / pdf_file.name)
                        copied_papers += 1
        if copied_bib or copied_papers:
            idx_res = subprocess.run(
                [sys.executable, str(workspace / "papers" / "build_index.py")],
                cwd=workspace,
                check=False,
                capture_output=True,
                text=True,
            )
            bib_indexed = idx_res.returncode == 0
        if not bib_indexed:
            (workspace / "papers" / "INDEX.md").write_text(
                "# Publications Index\n\n_Add BibTeX entries to `CV_latex/own-bib.bib` and run `python3 papers/build_index.py`._\n",
                encoding="utf-8",
            )

    # Optional module: UK Civil Service
    if cfg["features"].get("civil_service"):
        mod = TEMPLATE_DIR / "modules" / "civil_service"
        shutil.copy2(mod / "civil_service.py", workspace / "civil_service.py")
        os.chmod(workspace / "civil_service.py", 0o755)
        cs_dir = workspace / "procedures" / "civil_service"
        cs_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mod / "procedures" / "civil_service" / "sites.txt", cs_dir / "sites.txt")
        render_file(
            mod / "procedures" / "civil_service" / "identifiers.txt.tmpl",
            cs_dir / "identifiers.txt",
            ctx,
        )
        render_file(
            mod / "procedures" / "civil_service.md.tmpl",
            workspace / "procedures" / "civil_service.md",
            ctx,
        )

    # Optional module: GitHub Projects
    if cfg["features"].get("github_projects"):
        mod = TEMPLATE_DIR / "modules" / "github_projects"
        proj_dir = workspace / "projects"
        proj_dir.mkdir(exist_ok=True)
        shutil.copy2(mod / "projects" / "build_index.py", proj_dir / "build_index.py")
        manifest = json.loads((mod / "projects" / "manifest.json").read_text(encoding="utf-8"))
        manifest["github_username"] = cfg["features"].get("github_username", "")
        (proj_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (proj_dir / "INDEX.md").write_text(
            "# Software Projects Index\n\n_Add repositories to `projects/manifest.json` and run `python3 projects/build_index.py`._\n",
            encoding="utf-8",
        )

    # Workspace .gitignore
    (workspace / ".gitignore").write_text(
        ".credentials/\n__pycache__/\n*.pyc\n*.tmp\nmedia/\n",
        encoding="utf-8",
    )

    # Initialize form_answers.json + locked email
    init_form_answers(workspace, cfg, primary_email)

    # Optional source CV copy for Stage-2 onboarding
    copied_cv = None
    if source_cv:
        src_path = Path(source_cv).expanduser().resolve()
        if src_path.is_file():
            dst_cv = workspace / "documents" / "source_material" / src_path.name
            shutil.copy2(src_path, dst_cv)
            copied_cv = str(dst_cv.relative_to(workspace))
            cfg["onboarding"]["source_cv_path"] = copied_cv
            (workspace / "config.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "agents_chars": len(agents_preview),
        "copied_cv": copied_cv,
        "copied_bib": copied_bib,
        "copied_papers": copied_papers,
        "bib_indexed": bib_indexed,
    }
