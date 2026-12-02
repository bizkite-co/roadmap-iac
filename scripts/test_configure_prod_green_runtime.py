#!/usr/bin/env python3
"""Local tests for the generated PROD-green runtime script; no AWS calls."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import configure_prod_green_runtime as runtime  # noqa: E402


class ConfigureProdGreenRuntimeTest(unittest.TestCase):
    def run_generated(self, mode: str, initial: str) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "roadmap.env"
            env_file.write_text(initial, encoding="utf-8")
            env_file.chmod(0o640)
            stub = root / "systemctl"
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            result = subprocess.run(
                [sys.executable, "-c", runtime.remote_script(mode, str(env_file))],
                capture_output=True, text=True, check=False,
                env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"},
            )
            return result, env_file.read_text(encoding="utf-8")

    def test_explicit_passkeys_mode_writes_only_approved_prod_pair(self) -> None:
        result, content = self.run_generated(
            "cutover-ready-passkeys",
            "SPRING_PROFILES_ACTIVE=metrics,passkeys\n"
            "ROADMAP_WEBAUTHN_RP_ID=uat.roadmappartners.net\n"
            "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=https://uat.roadmappartners.net\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SPRING_PROFILES_ACTIVE=metrics,passkeys", content)
        self.assertIn("ROADMAP_WEBAUTHN_RP_ID=roadmappartners.net", content)
        self.assertIn("ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=https://roadmappartners.net", content)
        self.assertNotIn("uat.roadmappartners.net", content)

    def test_default_cutover_mode_strips_inherited_uat_passkeys(self) -> None:
        result, content = self.run_generated(
            "cutover-ready",
            "SPRING_PROFILES_ACTIVE=metrics,passkeys\n"
            "ROADMAP_WEBAUTHN_RP_ID=uat.roadmappartners.net\n"
            "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=https://uat.roadmappartners.net\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SPRING_PROFILES_ACTIVE=metrics", content)
        self.assertNotIn("passkeys", content)
        self.assertNotIn("ROADMAP_WEBAUTHN_", content)

    def test_prod_active_preserves_only_a_complete_approved_prod_pair(self) -> None:
        result, content = self.run_generated(
            "prod-active",
            "SPRING_PROFILES_ACTIVE=metrics,passkeys\n"
            "ROADMAP_WEBAUTHN_RP_ID=roadmappartners.net\n"
            "ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=https://roadmappartners.net\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SPRING_PROFILES_ACTIVE=metrics,passkeys", content)
        self.assertIn("ROADMAP_WEBAUTHN_RP_ID=roadmappartners.net", content)

    def test_prod_active_passkeys_writes_prod_settings_and_enables_outbound(self) -> None:
        result, content = self.run_generated("prod-active-passkeys", "SPRING_PROFILES_ACTIVE=metrics\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SPRING_PROFILES_ACTIVE=metrics,passkeys", content)
        self.assertIn("ROADMAP_WEBAUTHN_RP_ID=roadmappartners.net", content)
        self.assertIn("ROADMAP_WEBAUTHN_ALLOWED_ORIGINS=https://roadmappartners.net", content)
        self.assertIn("SUPPRESS_SMS_SEND=false", content)
        self.assertIn("outbound email, SMS, and SNS are enabled", result.stdout)

    def test_prod_active_rejects_partial_or_unapproved_passkey_configuration(self) -> None:
        initial = "SPRING_PROFILES_ACTIVE=metrics,passkeys\nROADMAP_WEBAUTHN_RP_ID=uat.roadmappartners.net\n"
        result, content = self.run_generated("prod-active", initial)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not the approved PROD pair", result.stderr)
        self.assertEqual(content, initial)

    @patch.object(runtime, "aws")
    def test_candidate_configuration_refuses_to_restart_the_live_green_host(self, aws: unittest.mock.Mock) -> None:
        aws.side_effect = [
            '{"Account":"865664998993"}',
            '[{"Id":"i-live-prod","Role":"PROD-ACTIVE"}]',
        ]
        with self.assertRaisesRegex(RuntimeError, "refusing a runtime restart on live PROD"):
            runtime.instance_id()

    @patch.object(runtime, "aws")
    def test_prod_active_mode_can_target_the_live_host(self, aws: unittest.mock.Mock) -> None:
        aws.side_effect = [
            '{"Account":"865664998993"}',
            '[{"Id":"i-live-prod","Role":"PROD-ACTIVE"}]',
        ]
        self.assertEqual(runtime.instance_id(allow_active=True), "i-live-prod")

    @patch.object(runtime, "aws")
    def test_prod_active_mode_requires_the_live_host_tag(self, aws: unittest.mock.Mock) -> None:
        aws.side_effect = [
            '{"Account":"865664998993"}',
            '[{"Id":"i-candidate","Role":"PROD-STANDBY"}]',
        ]
        with self.assertRaisesRegex(RuntimeError, "Expected PRS-PROD-GREEN to be the active PROD host"):
            runtime.instance_id(allow_active=True, require_active=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
