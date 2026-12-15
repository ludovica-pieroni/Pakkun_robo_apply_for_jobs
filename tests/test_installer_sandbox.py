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
            self.assertIn("python3 papers/build_index.py --fetch", onboarding_text)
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

    def test_prompt_source_bib_and_academic_index_build(self):
        sys.path.insert(0, str(REPO_ROOT / "installer"))
        import install as installer_mod

        with tempfile.TemporaryDirectory(prefix="jh_bib_") as tmp:
            bib_file = Path(tmp) / "pubs.bib"
            bib_file.write_text(
                "@article{example2025,\n"
                "  title = {Synthetic Benchmark Study},\n"
                "  author = {Alex Rivera},\n"
                "  journal = {Journal of Examples},\n"
                "  year = {2025},\n"
                "  doi = {10.1000/example2025}\n"
                "}\n",
                encoding="utf-8",
            )

            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=f'"{bib_file}"'):
                self.assertEqual(installer_mod.prompt_source_bib("linux"), str(bib_file))
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=str(Path(tmp) / "missing.bib")):
                self.assertEqual(installer_mod.prompt_source_bib("macos"), "")

            papers_dir = Path(tmp) / "my_papers"
            papers_dir.mkdir()
            # Minimal valid PDF so pdftotext succeeds if installed
            (papers_dir / "10.1000_example2025.pdf").write_bytes(
                b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
                b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
                b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>endobj\n"
                b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n"
                b"0000000058 00000 n \n0000000115 00000 n \n"
                b"trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n190\n%%EOF\n"
            )

            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=True), \
                 mock.patch.object(installer_mod, "prompt_yes_no", return_value=True), \
                 mock.patch.object(installer_mod, "pick_path_dialog", return_value=str(papers_dir)):
                self.assertEqual(installer_mod.prompt_source_papers_dir("linux"), str(papers_dir.resolve()))
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=f'"{papers_dir}"') as mocked_prompt:
                self.assertEqual(installer_mod.prompt_source_papers_dir("wsl2"), str(papers_dir.resolve()))
                self.assertIn("/mnt/c/Users/<username>/Documents/papers", mocked_prompt.call_args[0][0])
            with mock.patch.object(installer_mod, "has_gui_file_picker", return_value=False), \
                 mock.patch.object(installer_mod, "prompt_text", return_value=str(Path(tmp) / "no_such_dir")):
                self.assertEqual(installer_mod.prompt_source_papers_dir("linux"), "")

            oc_home = Path(tmp) / "openclaw_home"
            oc_home.mkdir()
            spec = make_spec(engine="latex", channel="webchat", academic=True)
            spec["source_bib"] = str(bib_file)
            spec["source_papers_dir"] = str(papers_dir)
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
            own_bib = (ws / "CV_latex" / "own-bib.bib").read_text(encoding="utf-8")
            self.assertIn("example2025", own_bib)
            self.assertTrue((ws / "papers" / "10.1000_example2025.pdf").is_file())
            index_md = (ws / "papers" / "INDEX.md").read_text(encoding="utf-8")
            self.assertIn("example2025", index_md)
            self.assertIn("Synthetic Benchmark Study", index_md)
            self.assertIn("Publications:", res.stdout)
            self.assertIn("and indexed into papers/INDEX.md", res.stdout)
            self.assertIn("Paper PDFs:   1 PDF(s) copied", res.stdout)
            self.assertIn("OK: Academic BibTeX & papers/INDEX.md present.", res.stdout)

    def test_dry_run_academic_succeeds_without_writing_disk(self):
        with tempfile.TemporaryDirectory(prefix="jh_dry_run_") as tmp:
            oc_home = Path(tmp) / "openclaw_home"
            oc_home.mkdir()
            spec = make_spec(engine="html", channel="webchat", academic=True)
            spec_path = Path(tmp) / "spec.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable, str(INSTALLER),
                    "--openclaw-home", str(oc_home),
                    "--non-interactive", "--skip-bootstrap", "--dry-run",
                    "--config", str(spec_path),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + "\n" + res.stderr)
            self.assertFalse((oc_home / "workspace-pakkun_robo_apply").exists())

    def test_academic_fetch_missing_pdfs_and_report(self):
        sys.path.insert(0, str(REPO_ROOT / "template" / "modules" / "academic" / "papers"))
        import build_index as bi

        with tempfile.TemporaryDirectory(prefix="jh_fetch_") as tmp:
            papers_dir = Path(tmp) / "papers"
            papers_dir.mkdir()
            entries = [
                {"ID": "open2025", "title": "Open Paper", "doi": "10.1000/open2025"},
                {"ID": "paywalled2025", "title": "Paywalled Paper", "doi": "10.1000/paywalled2025"},
            ]

            def fake_urls(entry, unpaywall_email=""):
                return ["https://example.org/open.pdf"] if entry["ID"] == "open2025" else []

            def fake_dl(url, dest, timeout=20):
                dest.write_bytes(b"%PDF-1.4\n")
                return True

            with mock.patch.object(bi, "PAPERS_DIR", papers_dir), \
                 mock.patch.object(bi, "_candidate_pdf_urls", side_effect=fake_urls), \
                 mock.patch.object(bi, "_download_pdf", side_effect=fake_dl):
                downloaded, missing = bi.fetch_missing_pdfs(entries)

            self.assertEqual(downloaded, ["10.1000_open2025.pdf"])
            self.assertTrue((papers_dir / "10.1000_open2025.pdf").is_file())
            self.assertEqual(len(missing), 1)
            self.assertEqual(missing[0][0], "paywalled2025")
            self.assertEqual(missing[0][3], "10.1000_paywalled2025.pdf")

            # Non-http(s) URLs are rejected and DOI URLs / trailing-slash arXiv URLs normalize cleanly
            self.assertFalse(bi._download_pdf("file:///etc/passwd", papers_dir / "bad.pdf"))
            self.assertEqual(
                bi.target_pdf_path({"ID": "x", "doi": "https://doi.org/10.1000/abc"}).name,
                "10.1000_abc.pdf",
            )
            self.assertEqual(
                bi._candidate_pdf_urls({"ID": "ax", "url": "https://arxiv.org/abs/2401.12345/"}),
                ["https://arxiv.org/pdf/2401.12345.pdf"],
            )

    def test_provider_extraction_and_ensure_model_auth(self):
        sys.path.insert(0, str(REPO_ROOT / "installer"))
        import install as installer_mod

        self.assertEqual(installer_mod.provider_from_model("openai/gpt-5.6-sol"), "openai")
        self.assertEqual(
            installer_mod.configured_providers(
                {"primary": "openai/gpt-5.6-sol", "fallbacks": ["google/gemini-2.5-flash"]},
                {"provider": "gemini"},
            ),
            ["openai", "google"],
        )
        # Embeddings provider already configured with an explicit api_key does not re-prompt
        self.assertEqual(
            installer_mod.configured_providers(
                {"primary": "openai/gpt-5.6-sol"},
                {"provider": "gemini", "api_key": "test-key"},
            ),
            ["openai"],
        )

        calls = []
        envs = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            envs.append(kwargs.get("env"))
            return mock.Mock(returncode=0)

        with mock.patch.object(installer_mod, "prompt_choice", side_effect=["oauth_openai", "api_key"]), \
             mock.patch.object(installer_mod.subprocess, "run", side_effect=fake_run):
            installer_mod.ensure_model_auth(
                "/usr/local/bin/openclaw",
                "pakkun_robo_apply",
                {"primary": "openai/gpt-5.6-sol", "fallbacks": ["google/gemini-2.5-flash"]},
                {},
                "wsl2",
                openclaw_home="/tmp/custom_openclaw",
            )

        self.assertEqual(
            calls[0],
            ["/usr/local/bin/openclaw", "models", "auth", "login", "--provider", "openai", "--agent", "pakkun_robo_apply"],
        )
        self.assertEqual(calls[1], ["/usr/local/bin/openclaw", "configure", "--section", "model"])
        self.assertEqual(
            calls[2],
            ["/usr/local/bin/openclaw", "models", "status", "--agent", "pakkun_robo_apply", "--check"],
        )
        for sub_env in envs:
            self.assertEqual(sub_env["OPENCLAW_HOME"], "/tmp/custom_openclaw")

if __name__ == "__main__":
    unittest.main()
