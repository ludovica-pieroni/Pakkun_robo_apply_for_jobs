#!/usr/bin/env python3
"""Safely back up and merge Job Hunter configuration into openclaw.json."""

import base64
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AVATAR_WEBP = REPO_ROOT / "assets" / "pakkun_robo_apply.webp"


def load_avatar_data_uri(avatar_path=None):
    """Encode the Pakkun WebP avatar as a data URI for OpenClaw identity.avatar."""
    path = Path(avatar_path) if avatar_path else DEFAULT_AVATAR_WEBP
    if not path.is_file():
        return None
    mime = "image/webp" if path.suffix.lower() == ".webp" else "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


ISOLATED_DENY_TOOLS = [
    "sessions_search",
    "sessions_list",
    "sessions_history",
    "sessions_send",
    "sessions_spawn",
    "session_status",
]


def build_agent_entry(cfg, openclaw_home, llm_cfg=None, embeddings_cfg=None):
    """Build an isolated OpenClaw agents.entries.<id> definition."""
    aid = cfg["agent"]["id"]
    display_name = cfg["agent"].get("display_name") or "Pakkun_robo_apply"
    workspace = str(Path(cfg["agent"]["workspace"]).resolve())
    agent_dir = str((Path(openclaw_home).resolve() / "agents" / aid / "agent"))
    first_name = cfg["candidate"]["first_name"]

    extra_paths = ["profile", "documents/source_material"]
    if cfg["features"].get("academic"):
        extra_paths.append("papers/INDEX.md")
    if cfg["features"].get("github_projects"):
        extra_paths.append("projects/INDEX.md")

    skills = ["browser-automation", "beapplied-job-applications"]
    if cfg["features"].get("github_projects"):
        skills.append("github")

    identity = {
        "name": display_name,
        "emoji": "\U0001f43e",
        "theme": (
            f"You are {display_name}, {first_name}'s dedicated Job Application Agent. Follow AGENTS.md strictly: "
            "complete onboarding first if onboarding.complete is false; never invent facts; "
            "never resubmit a logged role; use two-gate approval (Approval 1 for documents, "
            "Approval 2 for form answers) and submit ONLY after explicit `SUBMIT <job id>` confirmation."
        ),
    }
    avatar_uri = load_avatar_data_uri()
    if avatar_uri:
        identity["avatar"] = avatar_uri

    entry = {
        "name": display_name,
        "workspace": workspace,
        "agentDir": agent_dir,
        "identity": identity,
        "tools": {
            "alsoAllow": ["browser"],
            "deny": list(ISOLATED_DENY_TOOLS),
            "agentToAgent": {"send": []},
        },
        "memory": {
            "search": {
                "extraPaths": extra_paths,
            }
        },
        "skills": skills,
    }

    if llm_cfg and llm_cfg.get("primary"):
        model_block = {"primary": llm_cfg["primary"]}
        if llm_cfg.get("fallbacks"):
            model_block["fallbacks"] = list(llm_cfg["fallbacks"])
        entry["model"] = model_block

    if embeddings_cfg and embeddings_cfg.get("provider"):
        search = entry["memory"]["search"]
        search["provider"] = embeddings_cfg["provider"]
        if embeddings_cfg.get("model"):
            search["model"] = embeddings_cfg["model"]
        if embeddings_cfg.get("api_key"):
            search["remote"] = {"apiKey": embeddings_cfg["api_key"]}

    return entry


def patch_openclaw_json(
    openclaw_home,
    cfg,
    telegram_bot_token=None,
    llm_cfg=None,
    embeddings_cfg=None,
    dry_run=False,
):
    """Backup and atomically update <openclaw_home>/openclaw.json."""
    oc_home = Path(openclaw_home).expanduser().resolve()
    cfg_path = oc_home / "openclaw.json"
    aid = cfg["agent"]["id"]

    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    else:
        data = {}

    # Ensure browser configuration exists (headed by default for CAPTCHA/MFA).
    browser = data.setdefault("browser", {})
    browser.setdefault("enabled", True)
    browser.setdefault("headless", False)
    browser.setdefault("defaultProfile", "openclaw")

    # Add/update isolated agent entry.
    agents = data.setdefault("agents", {})
    entries = agents.setdefault("entries", {})
    entries[aid] = build_agent_entry(cfg, oc_home, llm_cfg=llm_cfg, embeddings_cfg=embeddings_cfg)

    # Ensure gateway.mode has a default so `openclaw gateway start` is not blocked on fresh installs.
    data.setdefault("gateway", {}).setdefault("mode", "local")

    # Wire Telegram bot account + routing binding when Telegram is enabled.
    if cfg["channel"].get("type") == "telegram":
        acct_id = cfg["channel"].get("telegram_account_id") or f"{aid}_bot"
        chat_id = str(cfg["channel"].get("telegram_chat_id") or "")
        tg_accounts = data.setdefault("channels", {}).setdefault("telegram", {}).setdefault("accounts", {})
        account_obj = tg_accounts.get(acct_id, {})
        account_obj["dmPolicy"] = "allowlist"
        if chat_id:
            account_obj["allowFrom"] = [chat_id]
            account_obj["groupAllowFrom"] = [chat_id]
            owner_entry = f"telegram:{chat_id}"
            owners = data.setdefault("commands", {}).setdefault("ownerAllowFrom", [])
            if owner_entry not in owners:
                owners.append(owner_entry)
        if telegram_bot_token:
            account_obj["botToken"] = telegram_bot_token
        tg_accounts[acct_id] = account_obj

        bindings = data.setdefault("bindings", [])
        route = {
            "type": "route",
            "agentId": aid,
            "match": {"channel": "telegram", "accountId": acct_id},
        }
        bindings[:] = [
            b for b in bindings
            if not (b.get("agentId") == aid and b.get("match", {}).get("channel") == "telegram")
        ]
        bindings.append(route)

    if dry_run:
        print(f"  [dry-run] would write updated openclaw.json at {cfg_path}")
        return {"config_path": str(cfg_path), "backup_path": None}

    oc_home.mkdir(parents=True, exist_ok=True)
    # Create agentDir and mirror bundled BeApplied skill into workshop-skills as well
    agent_dir = oc_home / "agents" / aid / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    ws_skill = Path(cfg["agent"]["workspace"]) / "skills" / "beapplied-job-applications"
    if ws_skill.is_dir():
        shutil.copytree(
            ws_skill,
            agent_dir / "workshop-skills" / "beapplied-job-applications",
            dirs_exist_ok=True,
        )

    backup_path = None
    if cfg_path.exists():
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup_path = oc_home / f"openclaw.json.bak_before_{aid}_{stamp}"
        shutil.copy2(cfg_path, backup_path)
        os.chmod(backup_path, 0o600)

    fd, tmp = tempfile.mkstemp(dir=oc_home, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_path)

    return {"config_path": str(cfg_path), "backup_path": str(backup_path) if backup_path else None}
