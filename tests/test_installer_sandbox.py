"""End-to-end sandbox tests for installer/install.py (never touches real ~/.openclaw)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALLER = REPO_ROOT / "installer" / "install.py"


def make_spec(
    engine="html",
    channel="telegram",
    academic=False,
    civil_service=False,
    github_projects=False,
    salary_mode="ask",
):
    return {
        "primary_email": "alex.rivera@example.com",
        "telegram_bot_token": "000000:TEST-TOKEN-NOT-REAL" if channel == "telegram" else None,
        "portal_password": "ExamplePortalPassword!2026",
        "llm_cfg": {"primary": "openai/gpt-5.5", "fallbacks": ["google/gemini-2.5-flash"]},
        "embeddings_cfg": {"provider": "gemini", "model": "gemini-embedding-001"},
        "cfg": {
            "schema_version": 1,
            "candidate": {
                "full_name": "Alex Rivera",
                "first_name": "Alex",
                "file_prefix": "AR",
                "home_country": "UK",
            },
            "agent": {"id": "pakkun_robo_apply", "display_name": "Pakkun_robo_apply", "workspace": "", "openclaw_home": ""},
            "channel": {
                "type": channel,
                "telegram_account_id": "pakkun_robo_apply_bot" if channel == "telegram" else "",
                "telegram_chat_id": "999888777" if channel == "telegram" else "",
            },
            "documents": {
                "engine": engine,
                "page_size": "A4",
                "default_cv_max_pages": 2,
                "cover_letter_max_pages": 2,
                "chromium_bin": "auto",
            },
            "secrets": {"backend": "file", "service_name": "openclaw-job-hunter-test"},
            "features": {
                "academic": academic,
                "civil_service": civil_service,
                "github_projects": github_projects,
                "github_username": "alexrivera" if github_projects else "",
            },
            "policies": {
                "salary_mode": salary_mode,
                "salary_cap": 95000 if salary_mode == "advert_max_capped" else None,
                "salary_target": None,
                "auto_demographics": False,
                "standing_consents": {
                    "privacy_and_terms": False,
                    "talent_pool_matching": False,
                    "ai_screening_notice": False,
                    "ai_use_declaration": "ask",
                },
            },
            "onboarding": {"complete": False, "source_cv_path": None},
        },
    }


class TestInstallerSandbox(unittest.TestCase):
    def test_html_telegram_install_and_backup(self):
        with tempfile.TemporaryDirectory(prefix="jh_sandbox_") as tmp:
            oc_home = Path(tmp) / "openclaw_home"
            oc_home.mkdir()
            # Pre-seed an existing openclaw.json to verify safe backup + non-destructive merge
            (oc_home / "openclaw.json").write_text(
                json.dumps({"agents": {"entries": {"other_agent": {"name": "Other"}}}}),
                encoding="utf-8",
            )
            spec_path = Path(tmp) / "spec.json"
            spec_path.write_text(json.dumps(make_spec(engine="html", channel="telegram")), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable, str(INSTALLER),
                    "--openclaw-home", str(oc_home),
                    "--non-interactive", "--skip-bootstrap",
                    "--config", str(spec_path),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + "\n" + res.stderr)

            ws = oc_home / "workspace-pakkun_robo_apply"
            self.assertTrue((ws / "AGENTS.md").is_file())
            self.assertTrue((ws / "IDENTITY.md").is_file())
            self.assertIn("Pakkun_robo_apply", (ws / "IDENTITY.md").read_text(encoding="utf-8"))
            self.assertTrue((ws / "assets" / "pakkun_robo_apply.png").is_file())
            self.assertTrue((ws / "assets" / "pakkun_robo_apply.webp").is_file())
            self.assertTrue((ws / "USER.md").is_file())
            self.assertTrue((ws / "CV_html" / "cv.html").is_file())
            self.assertFalse((ws / "CV_latex").exists())
            self.assertFalse((ws / "civil_service.py").exists())
            self.assertTrue((ws / "form_answers.lock.json").is_file())
            self.assertTrue((ws / "skills" / "beapplied-job-applications" / "SKILL.md").is_file())

            # Verify backup created & existing agent preserved
            backups = list(oc_home.glob("openclaw.json.bak_before_pakkun_robo_apply_*"))
            self.assertEqual(len(backups), 1)
            patched = json.loads((oc_home / "openclaw.json").read_text(encoding="utf-8"))
            self.assertIn("other_agent", patched["agents"]["entries"])
            jh = patched["agents"]["entries"]["pakkun_robo_apply"]
            self.assertEqual(jh["name"], "Pakkun_robo_apply")
            self.assertEqual(jh["identity"]["name"], "Pakkun_robo_apply")
            self.assertTrue(jh["identity"]["avatar"].startswith("data:image/webp;base64,"))
            self.assertIn("sessions_list", jh["tools"]["deny"])
            self.assertNotIn("agentToAgent", jh["tools"])
            self.assertEqual(patched["gateway"]["mode"], "local")
            self.assertIn("telegram:999888777", patched["commands"]["ownerAllowFrom"])
            tg_acct = patched["channels"]["telegram"]["accounts"]["pakkun_robo_apply_bot"]
            self.assertEqual(tg_acct["groupAllowFrom"], ["999888777"])
            self.assertEqual(patched["channels"]["telegram"]["accounts"]["pakkun_robo_apply_bot"]["allowFrom"], ["999888777"])
            self.assertTrue(any(b["agentId"] == "pakkun_robo_apply" for b in patched["bindings"]))

            # Verify portal password stored in sandbox fallback store
            pw = subprocess.run(
                [sys.executable, str(ws / "portal_secrets.py"), "get", "default-portal-login"],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertEqual(pw.returncode, 0, msg=pw.stderr)
            self.assertEqual(pw.stdout.strip(), "ExamplePortalPassword!2026")

    def test_latex_all_modules_webchat_install(self):
        with tempfile.TemporaryDirectory(prefix="jh_sandbox_all_") as tmp:
            oc_home = Path(tmp) / "openclaw_home"
            spec_path = Path(tmp) / "spec.json"
            spec = make_spec(
                engine="latex",
                channel="webchat",
                academic=True,
                civil_service=True,
                github_projects=True,
                salary_mode="advert_max_capped",
            )
            spec_path.write_text(json.dumps(spec), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable, str(INSTALLER),
                    "--openclaw-home", str(oc_home),
                    "--non-interactive", "--skip-bootstrap",
                    "--config", str(spec_path),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + "\n" + res.stderr)

            ws = oc_home / "workspace-pakkun_robo_apply"
            self.assertTrue((ws / "CV_latex" / "cv-llt.tex").is_file())
            self.assertTrue((ws / "CV_latex" / "research_statement_template.tex").is_file())
            self.assertTrue((ws / "papers" / "build_index.py").is_file())
            self.assertTrue((ws / "projects" / "build_index.py").is_file())
            self.assertTrue((ws / "civil_service.py").is_file())
            self.assertTrue((ws / "procedures" / "civil_service.md").is_file())
            onboarding_text = (ws / "procedures" / "onboarding.md").read_text(encoding="utf-8")
            self.assertIn("procedures/civil_service/identifiers.txt", onboarding_text)
            self.assertNotIn("{{", onboarding_text)

            agents_text = (ws / "AGENTS.md").read_text(encoding="utf-8")
            self.assertLess(len(agents_text), 20000)
            self.assertIn("95,000", agents_text)
            self.assertNotIn("{{", agents_text)

            patched = json.loads((oc_home / "openclaw.json").read_text(encoding="utf-8"))
            self.assertNotIn("channels", patched)
            jh = patched["agents"]["entries"]["pakkun_robo_apply"]
            self.assertIn("papers/INDEX.md", jh["memory"]["search"]["extraPaths"])
            self.assertIn("projects/INDEX.md", jh["memory"]["search"]["extraPaths"])
            self.assertIn("github", jh["skills"])

    def test_cv_path_examples_and_headless_picker_detection(self):
        sys.path.insert(0, str(REPO_ROOT / "installer"))
        import install as installer_mod

        self.assertIn("/Users/<username>/", installer_mod.cv_path_example("macos"))
        self.assertIn("/mnt/c/Users/<username>/", installer_mod.cv_path_example("wsl2"))
        self.assertIn("/home/<username>/", installer_mod.cv_path_example("linux"))

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(installer_mod.has_gui_file_picker("linux"))

    def test_prompt_source_cv_picker_and_text_fallback(self):
        sys.path.insert(0, str(REPO_ROOT / "installer"))
        import install as installer_mod

        with tempfile.TemporaryDirectory(prefix="jh_cv_pick_") as tmp:
            cv_file = Path(tmp) / "sample_cv.pdf"
            cv_file.write_bytes(b"%PDF-1.4\n")

            # GUI picker selected path
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=True), \
                 mock.patch.object(installer_mod, "prompt_yes_no", return_value=True), \
                 mock.patch.object(installer_mod, "pick_cv_file_dialog", return_value=str(cv_file)):
                self.assertEqual(installer_mod.prompt_source_cv("linux"), str(cv_file))

            # Headless fallback with dragged/quoted path
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=f'"{cv_file}"') as mocked_prompt:
                self.assertEqual(installer_mod.prompt_source_cv("wsl2"), str(cv_file))
                self.assertIn("/mnt/c/Users/<username>/", mocked_prompt.call_args[0][0])

            # Non-existent path returns empty string
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=str(Path(tmp) / "missing.pdf")):
                self.assertEqual(installer_mod.prompt_source_cv("macos"), "")

    def test_source_cv_copy_confirmation_and_smoke_check(self):
        with tempfile.TemporaryDirectory(prefix="jh_cv_copy_") as tmp:
            oc_home = Path(tmp) / "openclaw_home"
            oc_home.mkdir()
            src_cv = Path(tmp) / "sample_cv.pdf"
            src_cv.write_bytes(b"%PDF-1.4\n% synthetic test file\n")

            spec = make_spec(engine="html", channel="webchat")
            spec["source_cv"] = str(src_cv)
            spec_path = Path(tmp) / "spec.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable, str(INSTALLER),
                    "--openclaw-home", str(oc_home),
                    "--non-interactive", "--skip-bootstrap",
                    "--config", str(spec_path),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + "\n" + res.stderr)

            ws = oc_home / "workspace-pakkun_robo_apply"
            copied = ws / "documents" / "source_material" / "sample_cv.pdf"
            self.assertTrue(copied.is_file())
            cfg = json.loads((ws / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["onboarding"]["source_cv_path"], "documents/source_material/sample_cv.pdf")
            self.assertIn("Source CV:", res.stdout)
            self.assertIn("OK: Source CV verified at documents/source_material/sample_cv.pdf.", res.stdout)


if __name__ == "__main__":
    unittest.main()
