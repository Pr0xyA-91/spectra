#!/usr/bin/env python3
"""
Unit tests for SPECTRA opt-in Local AI orchestration (`spectra_ai.py`),
SPECTRA-themed Firmware Inspector HTML report generation (`hmi_inspector.py`),
and customer AI summary embedding in `gui_widgets.generate_service_report_html`.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import gui_widgets
import hmi_inspector
import spectra_ai
from tests.test_hmi_inspector import create_synthetic_elf_binary


class _FakeHttpResponse(io.BytesIO):
    def __init__(self, payload: dict, status: int = 200):
        # Support both raw dict JSON and llama-server OpenAI SSE stream convenience
        if isinstance(payload, dict) and "response" in payload and "choices" not in payload:
            sse = (
                "data: " + json.dumps({"choices": [{"delta": {"content": payload["response"]}, "finish_reason": "stop"}]}) + "\n\n"
                "data: [DONE]\n\n"
            ).encode("utf-8")
            super().__init__(sse)
        else:
            super().__init__(json.dumps(payload).encode("utf-8"))
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


class TestSpectraAiOrchestrator(unittest.TestCase):
    def setUp(self):
        with spectra_ai._ai_lock:
            spectra_ai._ai_enabled = False
            spectra_ai._preferred_model = ""
            spectra_ai._auto_unload = True
            spectra_ai._task_state.update({
                "active": False,
                "task_id": "",
                "task_label": "",
                "step": "IDLE",
                "detail": "",
                "current": 0,
                "total": 0,
                "percent": 0,
                "eta_seconds": None,
                "model": "",
                "cancel_requested": False,
                "error": "",
                "started_at": 0.0,
            })

    def tearDown(self):
        with patch.object(hmi_inspector.KalermHmiInspector, "control_local_ai", return_value={"status": "STOPPED"}):
            spectra_ai.set_ai_enabled(False)

    def test_default_state_is_off(self):
        """AI must default to OFF so it does not consume RAM/CPU on startup."""
        self.assertFalse(spectra_ai.is_ai_enabled())

    def test_resolve_active_model_selects_installed_gemma_model(self):
        """When llama-server binary and Gemma model are installed, resolution succeeds."""
        spectra_ai._ai_enabled = True
        with patch.object(
            hmi_inspector.KalermHmiInspector,
            "check_local_llama",
            return_value={"available": False, "binary_installed": True, "models": ["gemma4:e2b"]},
        ):
            ok, model_name, err = spectra_ai._resolve_active_model()

        self.assertTrue(ok)
        self.assertEqual(model_name, "gemma4:e2b")
        self.assertIsNone(err)

    def test_update_ai_config_persists_model_without_enabling_ai(self):
        """update_ai_config updates default model, auto_unload & auto_update_models while keeping AI OFF."""
        with tempfile.TemporaryDirectory() as td:
            cfg_file = os.path.join(td, "ai_config.json")
            with patch.object(spectra_ai, "AI_CONFIG_FILE", cfg_file), patch.object(
                hmi_inspector.KalermHmiInspector,
                "get_ai_system_status",
                return_value={"hardware": {"default_selected_model": "gemma4:e2b"}},
            ), patch.object(
                hmi_inspector.KalermHmiInspector,
                "get_ai_download_progress",
                return_value={"active": False},
            ):
                res = spectra_ai.update_ai_config(model="gemma4:e4b", auto_unload=False, auto_update_models=True)
                self.assertTrue(res["success"])
                self.assertFalse(res["ai_enabled"])
                self.assertEqual(res["preferred_model"], "gemma4:e4b")
                self.assertFalse(res["auto_unload"])
                self.assertTrue(res["auto_update_models"])
                with open(cfg_file, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["preferred_model"], "gemma4:e4b")
                self.assertFalse(saved["auto_unload"])
                self.assertTrue(saved["auto_update_models"])

    def test_control_local_ai_delete_model(self):
        """control_local_ai('delete', model) removes the GGUF model directory cleanly from disk."""
        with tempfile.TemporaryDirectory() as td:
            model_dir = os.path.join(td, "gemma3_1b")
            os.makedirs(model_dir, exist_ok=True)
            with open(os.path.join(model_dir, "gemma-3-1b-it-Q4_K_M.gguf"), "wb") as fh:
                fh.write(b"GGUF")
            with patch.object(hmi_inspector.KalermHmiInspector, "get_models_dir", return_value=td):
                res = hmi_inspector.KalermHmiInspector.control_local_ai("delete", "gemma3:1b")

            self.assertEqual(res["status"], "DELETED")
            self.assertFalse(os.path.exists(model_dir))

    def test_turning_off_cancels_task_and_stops_llama(self):
        """set_ai_enabled(False) must set cancel_requested, clear active task, and stop llama-server."""
        spectra_ai._ai_enabled = True
        spectra_ai.update_task_progress(active=True, task_id="test_task", percent=55, detail="Running...")
        with patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "STOPPED"},
        ) as mock_ctrl, patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"default_selected_model": "gemma4:e2b"}},
        ):
            res = spectra_ai.set_ai_enabled(False)

        self.assertTrue(res["success"])
        self.assertFalse(res["ai_enabled"])
        self.assertFalse(spectra_ai.is_ai_enabled())
        self.assertTrue(spectra_ai.is_cancel_requested())
        task = spectra_ai.get_task_progress()
        self.assertFalse(task["active"])
        self.assertEqual(task["step"], "STOPPED")
        mock_ctrl.assert_called_once_with("stop")

    def test_turning_on_with_start_runtime_starts_offline_llama(self):
        """set_ai_enabled(True, start_runtime=True) auto-starts llama-server when offline."""
        fake_before = {
            "hardware": {"default_selected_model": "gemma4:e2b"},
            "runtime": {"available": False, "models": ["gemma4:e2b"], "loaded_models": []},
            "binary_installed": True,
        }
        fake_after = {
            "hardware": {"default_selected_model": "gemma4:e2b"},
            "runtime": {"available": True, "models": ["gemma4:e2b"], "loaded_models": ["gemma4:e2b"]},
            "binary_installed": True,
        }
        with tempfile.TemporaryDirectory() as td:
            cfg_file = os.path.join(td, "ai_config.json")
            with patch.object(spectra_ai, "AI_CONFIG_FILE", cfg_file), patch.object(
                hmi_inspector.KalermHmiInspector,
                "get_ai_system_status",
                side_effect=[fake_before, fake_after],
            ), patch.object(
                hmi_inspector.KalermHmiInspector,
                "check_local_llama",
                return_value={"available": False, "binary_installed": True, "models": ["gemma4:e2b"]},
            ), patch.object(
                hmi_inspector.KalermHmiInspector,
                "control_local_ai",
                return_value={"status": "STARTED"},
            ) as mock_ctrl, patch.object(
                hmi_inspector.KalermHmiInspector,
                "get_ai_download_progress",
                return_value={"active": False},
            ):
                res = spectra_ai.set_ai_enabled(
                    True,
                    model="gemma4:e2b",
                    require_installed_model=True,
                    start_runtime=True,
                )

        self.assertTrue(res["success"])
        self.assertTrue(res["ai_enabled"])
        self.assertEqual(res["start_result"]["status"], "STARTED")
        mock_ctrl.assert_called_once_with("start", model="gemma4:e2b")

    def test_all_ai_features_fail_cleanly_when_off(self):
        """When AI is OFF, all orchestrator endpoints refuse cleanly without touching Ollama."""
        with patch("urllib.request.urlopen") as mock_urlopen:
            reg_res = spectra_ai.suggest_eeprom_mappings([{"addr": 16, "val": 42}])
            triage_res = spectra_ai.analyze_fault_triage({"heater_coffee_c": 92.0})
            sum_res = spectra_ai.generate_customer_service_summary({"total_cups": 100}, 95)
            joe_res = spectra_ai.match_joe_labels_with_ai(["Tasse Kaffee"], ["Coffee"])

        mock_urlopen.assert_not_called()
        self.assertFalse(reg_res["success"])
        self.assertIn("OFF", reg_res["error"])
        self.assertEqual(reg_res["suggestions"], [])
        self.assertFalse(triage_res["success"])
        self.assertIn("OFF", triage_res["error"])
        self.assertFalse(sum_res["success"])
        self.assertIn("OFF", sum_res["error"])
        self.assertEqual(joe_res, {})

    def _mock_llama_available(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch.object(
            hmi_inspector.KalermHmiInspector,
            "check_local_llama",
            return_value={"available": True, "binary_installed": True, "models": ["gemma4:e2b"]},
        ))
        stack.enter_context(patch.object(
            hmi_inspector.KalermHmiInspector,
            "ensure_model_loaded",
            return_value=(True, "ALREADY_RUNNING"),
        ))
        return stack

    def test_suggest_eeprom_mappings_success_and_progress_reset(self):
        spectra_ai._ai_enabled = True
        fake_llm = {
            "response": json.dumps({
                "suggested_name": "Milk Foam Calibration",
                "category": "calibration",
                "unit": "ticks",
                "confidence": "high",
                "reasoning": "Value changed during milk calibration cycle.",
            })
        }
        with self._mock_llama_available(), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 4}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "UNLOADED"},
        ), patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_llm)):
            res = spectra_ai.suggest_eeprom_mappings(
                candidates=[{"addr": 0x0024, "addr_hex": "0024", "val": 120, "prev_val": 110, "flips": ["b1"]}],
                context_registers=[{"addr": 0x0010, "val": 500, "name": "Espresso Count", "category": "counters"}],
                machine_model="Kalerm K95L",
            )

        self.assertTrue(res["success"])
        self.assertEqual(len(res["suggestions"]), 1)
        self.assertEqual(res["suggestions"][0]["suggested_name"], "Milk Foam Calibration")
        self.assertEqual(res["suggestions"][0]["category"], "calibration")
        self.assertFalse(spectra_ai.get_task_progress()["active"])

    def test_analyze_fault_triage_success_and_progress_reset(self):
        spectra_ai._ai_enabled = True
        fake_llm = {
            "response": json.dumps({
                "summary": "Steam thermoblock temperature is below target setpoint.",
                "urgency": "medium",
                "probable_causes": ["NTC drift", "Triac thermal cutout"],
                "bench_checks": ["Measure TB2 NTC resistance", "Inspect thermal fuse continuity"],
            })
        }
        with self._mock_llama_available(), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "UNLOADED"},
        ), patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_llm)):
            res = spectra_ai.analyze_fault_triage(
                telemetry={"heater_coffee_c": 93.0, "heater_steam_c": 41.0, "flow_rate_mls": 0.0},
                stats_summary={"machine_model": "Kalerm K95L", "health_score": 78, "alerts": ["Steam slow"]},
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["triage"]["urgency"], "MEDIUM")
        self.assertEqual(len(res["triage"]["bench_checks"]), 2)
        self.assertFalse(spectra_ai.get_task_progress()["active"])

    def test_generate_customer_service_summary_success(self):
        spectra_ai._ai_enabled = True
        fake_llm = {
            "response": json.dumps({
                "customer_summary": "Your machine completed 1,240 brews and is operating reliably.",
                "recommended_next_service": "Schedule a routine descaling cycle next month.",
            })
        }
        with self._mock_llama_available(), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "UNLOADED"},
        ), patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_llm)):
            res = spectra_ai.generate_customer_service_summary(
                summary={"machine_model": "Jura WE8", "total_cups": 1240, "alerts": []},
                health_score=94,
            )

        self.assertTrue(res["success"])
        self.assertIn("1,240", res["customer_summary"])
        self.assertIn("descaling", res["recommended_next_service"])
        self.assertFalse(spectra_ai.get_task_progress()["active"])

    def test_match_joe_labels_with_ai_filters_to_canonical_candidates(self):
        spectra_ai._ai_enabled = True
        fake_llm = {
            "response": json.dumps({
                "mappings": {
                    "Milchschaum": "Milk Foam",
                    "UnknownItem": "NotInCanonicalList",
                }
            })
        }
        with self._mock_llama_available(), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "UNLOADED"},
        ), patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_llm)):
            mapped = spectra_ai.match_joe_labels_with_ai(
                ["Milchschaum", "UnknownItem"],
                ["Espresso", "Milk Foam", "Cappuccino"],
            )

        self.assertEqual(mapped, {"Milchschaum": "Milk Foam"})
        self.assertFalse(spectra_ai.get_task_progress()["active"])


class TestSpectraThemedReports(unittest.TestCase):
    def test_firmware_inspector_html_report_spectra_theme_and_container_types(self):
        """export_bug_report HTML uses SPECTRA theme and handles ANDROID_APK / MCU_CTR_BIN without KeyError."""
        raw_elf = create_synthetic_elf_binary(
            extra_cs_entries=[("msg_hello", "Ahoj <Svete>")],
            extra_en_entries=[("msg_hello", "Hello <World>")],
        )
        for ftype in ("ANDROID_APK", "MCU_CTR_BIN", "ELF32_LVGL"):
            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as bf:
                bf.write(raw_elf)
                bin_path = bf.name
            with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as tf:
                out_path = tf.name
            try:
                insp = hmi_inspector.KalermHmiInspector(bin_path)
                insp.container_type = ftype
                if ftype == "ANDROID_APK":
                    insp.apk_meta = {"sig_scheme": "APK Signature Scheme v2", "cert_count": 1, "min_sdk": "21", "target_sdk": "30"}
                elif ftype == "MCU_CTR_BIN":
                    insp.mcu_meta = {"chip_family": "STM32H7xx", "vector_table_sp": "0x20020000", "reset_handler": "0x08000401"}

                sample_findings = [
                    {
                        "id": "AUDIT-UI-cs-CZ-msg_hello",
                        "severity": "WARNING",
                        "category": "UI Layout",
                        "locale": "cs-CZ",
                        "key": "msg_hello",
                        "current_val": "Hello <World>",
                        "expected_val": "Ahoj",
                        "vma": 0x1000,
                        "file_offset": 0x200,
                        "status": "DETECTED",
                        "description": "Text <clipped>",
                    }
                ]
                with patch.object(insp, "run_audit", return_value=sample_findings):
                    saved_path = insp.export_bug_report(out_path, format_type="html", target_locale="cs-CZ")

                self.assertEqual(os.path.abspath(out_path), saved_path)
                with open(out_path, "r", encoding="utf-8") as fh:
                    html_doc = fh.read()
                self.assertIn("SPECTRA Firmware Inspector Report", html_doc)
                self.assertIn("<title>SPECTRA Firmware Engineering Audit</title>", html_doc)
                self.assertIn("#070709", html_doc)
                self.assertIn("#FCEE09", html_doc)
                self.assertIn("#00F0FF", html_doc)
                # Ensure escaping worked for untrusted binary/XML content
                self.assertIn("Hello &lt;World&gt;", html_doc)
                self.assertIn("Text &lt;clipped&gt;", html_doc)
            finally:
                for p in (bin_path, out_path):
                    if os.path.exists(p):
                        os.unlink(p)

    def test_service_report_html_escapes_optional_ai_summary(self):
        summary = {
            "machine_model": "Jura E8",
            "total_cups": 350,
            "categories": {"Beverages": [{"name": "Espresso", "val": 200}]},
            "maintenance": [],
            "alerts": [],
        }
        html_with_ai = gui_widgets.generate_service_report_html(
            summary=summary,
            health_score=92,
            technician_checklist=[("Verify water hardness", True)],
            ai_summary={
                "customer_summary": "Clean machine <script>alert(1)</script> next week.",
                "recommended_next_service": "Descale <soon>.",
            },
        )
        self.assertIn("Customer Service Summary", html_with_ai)
        self.assertIn("Clean machine &lt;script&gt;alert(1)&lt;/script&gt; next week.", html_with_ai)
        self.assertIn("Descale &lt;soon&gt;.", html_with_ai)

        html_without_ai = gui_widgets.generate_service_report_html(
            summary=summary,
            health_score=92,
            technician_checklist=[("Verify water hardness", True)],
        )
        self.assertNotIn("Customer Service Summary", html_without_ai)


class TestEepromOffsetCalibrationAndReporting(unittest.TestCase):
    def setUp(self):
        with spectra_ai._ai_lock:
            spectra_ai._ai_enabled = False
            spectra_ai._task_state["cancel_requested"] = False

    def tearDown(self):
        with patch.object(hmi_inspector.KalermHmiInspector, "control_local_ai", return_value={"status": "STOPPED"}):
            spectra_ai.set_ai_enabled(False)

    def test_calibrate_offsets_ground_truth_guardrail_and_local_apply(self):
        import profiles_db
        import spectra_probe
        import stats_collector

        sample_bundle = {
            "identity": {"model_name": "Test Custom Jura", "article_number": "99999"},
            "gateways": {"TY:": "ty:EF999M V01.00"},
            "eeprom_words": {
                "0x0180": 142,   # Espresso
                "0x0182": 85,    # Coffee
                "0x0189": 12,    # 2x Espresso
                "0x0008": 19,    # Cleaning
                "0x0163": 0x0044,  # 68%
                "0x0050": 999,   # Decoy wrong address
            },
            "joe_ground_truth": {
                "model_name": "Test Custom Jura",
                "products": {"Espresso": 142, "Coffee": 85, "2x Espresso": 12},
                "maintenance": {"Cleaning": 19},
                "cockpit": {"Cleaning": "68%"},
            },
        }

        # 1. Refuses cleanly while AI is OFF
        off_res = spectra_ai.calibrate_eeprom_offsets_from_joe(sample_bundle)
        self.assertFalse(off_res["success"])
        self.assertIn("OFF", off_res["error"])

        # 2. When ON, guards against bogus hallucinated address (0x0050 has 999 != 85) and keeps exact match (0x0182)
        spectra_ai._ai_enabled = True
        fake_llm = {
            "response": json.dumps({
                "products": [
                    {"name": "Espresso", "addr": "0x0180", "is_double": False, "reason": "Bank 0x0180"},
                    {"name": "Coffee", "addr": "0x0050", "is_double": False, "reason": "Wrong guess"},
                    {"name": "2x Espresso", "addr": "0x0189", "is_double": True, "reason": "Double bank"},
                ],
                "maintenance": [
                    {"name": "Cleaning", "addr": "0x0008", "reason": "Standard clean counter"},
                ],
                "maintenance_pct": [
                    {"name": "Cleaning", "addr": "0x0163", "byte": "low", "reason": "Low byte equals 68%"},
                ],
                "notes": "Aligned counters to bank 0x0180.",
            })
        }

        with patch.object(
            hmi_inspector.KalermHmiInspector,
            "check_local_llama",
            return_value={"available": True, "binary_installed": True, "models": ["gemma4:e2b"]},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "ensure_model_loaded",
            return_value=(True, "ALREADY_RUNNING"),
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "control_local_ai",
            return_value={"status": "UNLOADED"},
        ), patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_llm)):
            cal_res = spectra_ai.calibrate_eeprom_offsets_from_joe(sample_bundle)

        self.assertTrue(cal_res["success"])
        ov = cal_res["override"]
        prod_by_name = {p["name"]: p for p in ov["products"]}
        self.assertEqual(prod_by_name["Espresso"]["addr"], 0x0180)
        # Verify wrong LLM guess 0x0050 was rejected and fell back to exact EEPROM match 0x0182
        self.assertEqual(prod_by_name["Coffee"]["addr"], 0x0182)
        self.assertEqual(prod_by_name["2x Espresso"]["addr"], 0x0189)
        self.assertTrue(prod_by_name["2x Espresso"]["is_double"])
        self.assertEqual(ov["maintenance"][0]["addr"], 0x0008)
        self.assertEqual(ov["maintenance_pct"][0]["joe_pct"], 68)
        self.assertEqual(ov["maintenance_pct"][0]["byte"], "low")

        # 3. Persist locally and apply immediately on a JuraStatsSession
        with tempfile.TemporaryDirectory() as td:
            temp_ov_file = os.path.join(td, "eeprom_overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", temp_ov_file):
                saved = profiles_db.save_eeprom_offset_override(ov)
                self.assertEqual(saved["override_key"], "99999")
                fetched = profiles_db.get_eeprom_offset_override("EF999M V01.00", article_number="99999")
                self.assertIsNotNone(fetched)

                sess = stats_collector.JuraStatsSession("MOCK")
                sess.ef_code = "EF999M V01.00"
                sess.model_family = "Test Custom Jura"
                sess.telemetry = {"article_number": "99999"}
                sess.last_eeprom = {0x0180: 142, 0x0182: 85, 0x0189: 12, 0x0008: 19, 0x0163: 0x0044}
                self.assertTrue(sess.apply_local_offset_override())

                summary = sess.get_structured_summary()
                self.assertEqual(summary["total_preparations"], 142 + 85 + 12)
                self.assertEqual(summary["total_cups"], 142 + 85 + (12 * 2))
                self.assertEqual(summary["maintenance"][0]["count"], 19)
                self.assertEqual(summary["maintenance"][0]["percentage"], 68)
                self.assertTrue(summary["offset_override"]["active"])

                self.assertTrue(profiles_db.delete_eeprom_offset_override("99999"))
                self.assertIsNone(profiles_db.get_eeprom_offset_override("EF999M V01.00"))

        # 4. Community upload includes Verified Offset Fix section + title tag
        sample_bundle["ai_offset_fix"] = ov
        captured_requests = []

        def fake_urlopen(req, timeout=20, context=None, **kwargs):
            captured_requests.append(json.loads(req.data.decode("utf-8")))
            return _FakeHttpResponse({"html_url": "https://github.com/Pr0xyA-91/spectra-captures/issues/123"})

        import github_auth
        with patch.object(github_auth, "resolve_token", return_value={"token": "ghp_test"}), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            ok, msg, url = spectra_probe.upload_capture_to_community_repo(bundle_data=sample_bundle)

        self.assertTrue(ok)
        self.assertIn("issues/123", url)
        self.assertTrue(captured_requests[0]["title"].startswith("[Offset Fix + Capture]"))
        self.assertIn("Verified EEPROM Offset Fix (Local AI Calibration)", captured_requests[0]["body"])
        self.assertIn("`0x0180`", captured_requests[0]["body"])

        # Verify the Capture JSON Data block satisfies spectra-captures index schema (even without input metadata)
        import re as _re
        json_blocks = [
            json.loads(m.group(1))
            for m in _re.finditer(r"```json\s*(\{.*?\})\s*```", captured_requests[0]["body"], _re.DOTALL)
        ]
        self.assertEqual(len(json_blocks), 2)
        self.assertEqual(json_blocks[0].get("schema"), "spectra.offset_patch.v1")
        capture_block = json_blocks[1]
        for required_key in ("metadata", "identity", "gateways", "eeprom_words"):
            self.assertIn(required_key, capture_block)
        self.assertTrue(capture_block["metadata"].get("timestamp"))
        self.assertTrue(capture_block["metadata"].get("spectra_build"))


class TestStreamingAndVisionCalibration(unittest.TestCase):
    def setUp(self):
        spectra_ai.set_ai_enabled(True)
        with spectra_ai._ai_lock:
            spectra_ai._preferred_model = "gemma3:1b"
            spectra_ai._auto_unload = False

    def tearDown(self):
        with patch.object(hmi_inspector.KalermHmiInspector, "control_local_ai", return_value={"status": "STOPPED"}):
            spectra_ai.set_ai_enabled(False)

    def test_streaming_sse_assembly_and_midstream_cancel(self):
        """_query_llama_json assembles multi-chunk OpenAI SSE and aborts if cancelled."""
        sse_lines = (
            "data: " + json.dumps({"choices": [{"delta": {"content": '{"summary": "Heater '}, "finish_reason": None}]}) + "\n\n"
            "data: " + json.dumps({"choices": [{"delta": {"content": 'nominal", "urgency": "low"}'}, "finish_reason": "stop"}]}) + "\n\n"
            "data: [DONE]\n\n"
        ).encode("utf-8")

        class _SseResp(io.BytesIO):
            def __init__(self, raw_bytes):
                super().__init__(raw_bytes)
                self.status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()
                return False

        with patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "ensure_model_loaded",
            return_value=(True, "ALREADY_RUNNING"),
        ), patch("urllib.request.urlopen", return_value=_SseResp(sse_lines)):
            parsed, err = spectra_ai._query_llama_json("Test prompt", "gemma3:1b")

        self.assertIsNone(err)
        self.assertEqual(parsed.get("summary"), "Heater nominal")
        self.assertEqual(parsed.get("urgency"), "low")

        # Cancel mid-flight
        with spectra_ai._ai_lock:
            spectra_ai._task_state["cancel_requested"] = True
        parsed2, err2 = spectra_ai._query_llama_json("Test prompt", "gemma3:1b")
        self.assertIsNone(parsed2)
        self.assertIn("Cancelled", err2)

    def test_extract_joe_from_image_requires_vision_or_uses_gemma3_4b(self):
        """Screenshot extraction uses gemma3:4b when present and passes OpenAI image_url payload."""
        captured_payloads = []

        class _VisionResp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=120):
            captured_payloads.append(json.loads(req.data.decode("utf-8")))
            content = json.dumps({
                "products": [{"name": "Espresso", "count": 412}, {"name": "Coffee", "count": 199}],
                "maintenance": [{"name": "Cleaning", "count": 14}],
                "cockpit": [{"name": "Filter", "percent": 80}],
                "notes": "Read cleanly from legacy service screen",
            })
            return _VisionResp(
                ("data: " + json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]}) + "\n\ndata: [DONE]\n\n").encode("utf-8")
            )

        with patch.object(
            hmi_inspector.KalermHmiInspector,
            "check_local_llama",
            return_value={"available": True, "binary_installed": True, "models": ["gemma3:1b", "gemma3:4b"]},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "ensure_model_loaded",
            return_value=(True, "ALREADY_RUNNING"),
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = spectra_ai.extract_joe_from_image_with_ai("data:image/png;base64,ZmFrZWltYWdl")

        self.assertTrue(res["success"])
        self.assertEqual(res["model"], "gemma3:4b")
        msg_content = captured_payloads[0]["messages"][0]["content"]
        self.assertTrue(any(p.get("type") == "image_url" and "ZmFrZWltYWdl" in p["image_url"]["url"] for p in msg_content))
        self.assertEqual(len(res["joe_data"]["products"]), 2)
        self.assertEqual(res["joe_data"]["products"]["Espresso"], 412)

    def test_calibrate_offsets_from_upload_screenshot_preview_diff(self):
        """calibrate_offsets_from_upload correlates screenshot counters and computes before/after diff."""
        fake_eeprom = {"0x0000": 412, "0x0002": 199, "0x0008": 14}
        extracted_joe = {
            "products": {"Espresso": 412, "Coffee": 199},
            "maintenance": {"Cleaning": 14},
            "cockpit": {},
        }

        with patch.object(
            spectra_ai,
            "extract_joe_from_image_with_ai",
            return_value={"success": True, "method": "vision:gemma3:4b", "model": "gemma3:4b", "joe_data": extracted_joe},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "check_local_llama",
            return_value={"available": True, "binary_installed": True, "models": ["gemma3:4b"]},
        ), patch.object(
            hmi_inspector.KalermHmiInspector,
            "get_ai_system_status",
            return_value={"hardware": {"recommended_threads": 2}},
        ), patch.object(
            spectra_ai,
            "_query_llama_json",
            return_value=({"products": [], "maintenance": [], "notes": "Exact match"}, None),
        ):
            res = spectra_ai.calibrate_offsets_from_upload(
                eeprom_words=fake_eeprom,
                file_name="legacy_service_screen.png",
                image_b64="data:image/png;base64,ZmFrZQ==",
                ty_str="EF634",
                model_name="ENA 7",
                article_number="13500",
                current_stats={"total_preps": 12, "products": [], "maintenance_counters": {}},
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["extraction_source"], "vision:gemma3:4b")
        self.assertEqual(res["matched_products"], 2)
        self.assertEqual(res["matched_maintenance"], 1)
        self.assertEqual(res["preview_before"]["total_preps"], 12)
        self.assertEqual(res["preview_after"]["total_preps"], 412 + 199)


class TestTlsUtilsAndEngineDownload(unittest.TestCase):
    def test_get_ssl_context_enforces_strict_verification(self):
        import ssl
        import tls_utils

        ctx = tls_utils.get_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_configure_process_tls_env_sets_ca_vars(self):
        import tempfile
        import types
        import tls_utils

        with tempfile.NamedTemporaryFile(suffix=".pem") as tf:
            fake_certifi = types.SimpleNamespace(where=lambda: tf.name)
            env_patch = {}
            with patch.dict(os.environ, env_patch, clear=False), patch.dict(sys.modules, {"certifi": fake_certifi}):
                os.environ.pop("SSL_CERT_FILE", None)
                os.environ.pop("REQUESTS_CA_BUNDLE", None)
                tls_utils.configure_process_tls_env()
                self.assertEqual(os.environ.get("SSL_CERT_FILE"), tf.name)
                self.assertEqual(os.environ.get("REQUESTS_CA_BUNDLE"), tf.name)

    def test_ai_manifest_and_direct_llama_update_detection(self):
        """Verify ai_manifest.json integrity and automated engine + GGUF model update detection."""
        manifest = hmi_inspector.KalermHmiInspector.load_ai_manifest(prefer_remote=False)
        self.assertEqual(manifest["engine"]["name"], "llama.cpp")
        self.assertIn("linux_x86_64_vulkan", manifest["engine"]["assets"])
        self.assertIn("linux_x86_64_cpu", manifest["engine"]["assets"])
        model_ids = [m["id"] for m in manifest["models"]]
        for expected in ("gemma3:1b", "gemma3:4b", "gemma4:e2b", "gemma4:e4b", "gemma4:26b", "gemma4:31b"):
            self.assertIn(expected, model_ids)

        # Simulate an outdated engine tag + outdated GGUF SHA-256 + deprecated legacy GGUF
        with tempfile.TemporaryDirectory() as td:
            models_dir = os.path.join(td, "models")
            base_dir = os.path.join(td, "llama-cpp")
            os.makedirs(base_dir, exist_ok=True)
            with open(os.path.join(base_dir, "engine_meta.json"), "w", encoding="utf-8") as ef:
                json.dump({"tag": "b00001", "variant": "linux_x86_64_vulkan", "managed": True}, ef)

            g3_dir = os.path.join(models_dir, "gemma3_1b")
            os.makedirs(g3_dir, exist_ok=True)
            with open(os.path.join(g3_dir, "gemma-3-1b-it-Q4_K_M.gguf"), "wb") as gf:
                gf.write(b"GGUF_OLD")
            with open(os.path.join(g3_dir, "model_meta.json"), "w", encoding="utf-8") as mf:
                json.dump({"id": "gemma3:1b", "gguf_file": "gemma-3-1b-it-Q4_K_M.gguf", "gguf_sha256": "0" * 64}, mf)

            # Deprecated legacy model file
            with open(os.path.join(models_dir, "qwen2.5-legacy.gguf"), "wb") as lf:
                lf.write(b"OLD")

            with patch.object(hmi_inspector.KalermHmiInspector, "get_models_dir", return_value=models_dir), patch.object(
                hmi_inspector.KalermHmiInspector, "get_llama_base_dir", return_value=base_dir
            ):
                upd = hmi_inspector.KalermHmiInspector.check_ai_updates(check_remote=False)

            self.assertTrue(upd["engine_update_available"])
            self.assertEqual(upd["installed_engine_tag"], "b00001")
            self.assertTrue(upd["has_updates"])
            self.assertEqual(len(upd["model_updates"]), 1)
            self.assertEqual(upd["model_updates"][0]["id"], "gemma3:1b")
            self.assertIn("qwen2.5-legacy.gguf", upd["deprecated_models"])


class TestWin32DialogFocus(unittest.TestCase):
    def test_win32_comdlg_sets_spectra_owner_hwnd_and_enablehook(self):
        import ctypes
        import types

        captured_ofn = {}

        def fake_get_save(ofn_byref):
            # ctypes.byref(struct) wraps struct in _obj on CPython
            ofn = getattr(ofn_byref, "_obj", ofn_byref)
            captured_ofn["hwndOwner"] = ofn.hwndOwner
            captured_ofn["Flags"] = ofn.Flags
            captured_ofn["lpfnHook"] = ofn.lpfnHook
            return 1

        fake_windll = types.SimpleNamespace(
            comdlg32=types.SimpleNamespace(
                GetSaveFileNameW=fake_get_save,
                GetOpenFileNameW=fake_get_save,
                CommDlgExtendedError=lambda: 0,
            )
        )

        with patch.object(ctypes, "windll", fake_windll, create=True), patch.object(
            hmi_inspector.KalermHmiInspector,
            "_find_win32_spectra_owner_hwnd",
            return_value=0x123456,
        ):
            status, chosen = hmi_inspector.KalermHmiInspector._win32_comdlg_dialog(
                is_save=True,
                filter_str="All Files (*.*)\0*.*\0\0",
                initial_dir="/tmp",
                title="Save Export",
                flags=0x00080802,
                default_filename="capture.json",
                default_ext="json",
            )

        self.assertEqual(status, "OK")
        self.assertEqual(chosen, "capture.json")
        self.assertEqual(captured_ofn["hwndOwner"], 0x123456)
        self.assertTrue(captured_ofn["Flags"] & 0x00000020)  # OFN_ENABLEHOOK
        self.assertIsNotNone(captured_ofn["lpfnHook"])


class TestOnDiskModelDetectionAndToggleGuard(unittest.TestCase):
    def tearDown(self):
        with patch.object(hmi_inspector.KalermHmiInspector, "control_local_ai", return_value={"status": "STOPPED"}):
            spectra_ai.set_ai_enabled(False)

    def test_discover_local_gguf_models_on_disk_when_server_stopped(self):
        """Installed Gemma GGUF models on disk must be reported even when llama-server is stopped."""
        with tempfile.TemporaryDirectory() as td:
            model_dir = os.path.join(td, "gemma4_e2b")
            os.makedirs(model_dir, exist_ok=True)
            with open(os.path.join(model_dir, "gemma-4-E2B-it-Q4_K_M.gguf"), "wb") as fh:
                fh.write(b"GGUF_DATA")
            with open(os.path.join(model_dir, "model_meta.json"), "w", encoding="utf-8") as mf:
                json.dump({"id": "gemma4:e2b", "gguf_file": "gemma-4-E2B-it-Q4_K_M.gguf"}, mf)

            with patch.object(hmi_inspector.KalermHmiInspector, "get_models_dir", return_value=td), patch(
                "urllib.request.urlopen", side_effect=ConnectionRefusedError("server stopped")
            ):
                chk = hmi_inspector.KalermHmiInspector.check_local_llama(timeout=0.05)

            self.assertFalse(chk["available"])
            self.assertEqual(chk["models"], ["gemma4:e2b"])

    def test_set_ai_enabled_refuses_when_no_models_installed(self):
        """set_ai_enabled(True, require_installed_model=True) rejects activation if 0 models are installed."""
        with tempfile.TemporaryDirectory() as td:
            cfg_file = os.path.join(td, "ai_config.json")
            empty_status = {"hardware": {"default_selected_model": "gemma4:e2b"}, "runtime": {"available": False, "models": []}}
            with patch.object(spectra_ai, "AI_CONFIG_FILE", cfg_file), patch.object(
                hmi_inspector.KalermHmiInspector, "get_ai_system_status", return_value=empty_status
            ), patch.object(
                hmi_inspector.KalermHmiInspector, "get_ai_download_progress", return_value={"active": False}
            ):
                res_empty = spectra_ai.set_ai_enabled(True, model="gemma3:1b", require_installed_model=True)
                self.assertFalse(res_empty["success"])
                self.assertTrue(res_empty.get("requires_model_install"))
                self.assertFalse(res_empty["ai_enabled"])
                self.assertFalse(spectra_ai.is_ai_enabled())

                has_model_status = {
                    "hardware": {"default_selected_model": "gemma4:e2b"},
                    "runtime": {"available": False, "models": ["gemma4:e2b"]},
                }
                with patch.object(hmi_inspector.KalermHmiInspector, "get_ai_system_status", return_value=has_model_status):
                    res_ok = spectra_ai.set_ai_enabled(True, model="gemma3:1b", require_installed_model=True)
                    self.assertTrue(res_ok["success"])
                    self.assertTrue(res_ok["ai_enabled"])
                    self.assertEqual(res_ok["preferred_model"], "gemma4:e2b")


class TestTxtCalibrationIdentityAndHarvester(unittest.TestCase):
    """Tests for .txt Local AI extraction, US/EU identity override, and calibration harvesting."""

    def test_calibrate_from_txt_file_extracts_identity_and_offsets(self):
        fake_eeprom = {0x0001: 420, 0x0002: 185, 0x0008: 12}
        # Verify deterministic .txt parser handles numbered beverage labels too
        import spectra_probe
        det = spectra_probe.parse_joe_csv_text("Model Name: Jura E8 (NA)\nSerial Number: SN123\n1 Espresso: 420\n")
        self.assertEqual(det["products"]["1 Espresso"], 420)
        self.assertEqual(det["serial_number"], "SN123")

        txt_report = (
            "Service Export Diagnostics\n"
            "Nameplate says Jura E8 (NA) 120V Art 15364, S/N 20240501001234.\n"
            "Counts reported by customer: 420 Espresso, 185 Coffee, 12 Cleanings.\n"
        )
        ai_txt_reply = {
            "model_name": "Jura E8 (NA)",
            "article_number": "15364",
            "serial_number": "20240501001234",
            "market_region": "US",
            "products": [{"name": "Espresso", "count": 420}, {"name": "Coffee", "count": 185}],
            "maintenance": [{"name": "Cleanings", "count": 12}],
            "cockpit": [],
            "notes": "Parsed US E8 15364 text dump.",
        }
        ai_cal_reply = {
            "products": [
                {"name": "Espresso", "addr": "0x0001", "is_double": False, "reason": "exact match"},
                {"name": "Coffee", "addr": "0x0002", "is_double": False, "reason": "exact match"},
            ],
            "maintenance": [
                {"name": "Cleanings", "addr": "0x0008", "reason": "cleaning match"},
            ],
            "maintenance_pct": [],
            "notes": "Matched US E8 counters",
        }
        with patch.object(spectra_ai, "_resolve_active_model", return_value=(True, "qwen2.5:0.5b", "")), patch.object(
            spectra_ai,
            "is_cancel_requested",
            return_value=False,
        ), patch.object(
            spectra_ai,
            "_query_llama_json",
            side_effect=[(ai_txt_reply, ""), (ai_cal_reply, "")],
        ), patch.object(spectra_ai, "_maybe_auto_unload"):
            res = spectra_ai.calibrate_offsets_from_upload(
                eeprom_words={f"0x{k:04X}": v for k, v in fake_eeprom.items()},
                file_name="machine_dump.txt",
                csv_text=txt_report,
                ty_str="EF532M",
                model_name="Generic Jura",
                article_number="15000",
                model="qwen2.5:0.5b",
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["detected_identity"]["model_name"], "Jura E8 (NA)")
        self.assertEqual(res["detected_identity"]["article_number"], "15364")
        self.assertEqual(res["detected_identity"]["serial_number"], "20240501001234")
        self.assertEqual(res["detected_identity"]["market_region"], "US")
        self.assertEqual(res["override"]["model_name"], "Jura E8 (NA)")
        self.assertEqual(res["matched_products"], 2)
        self.assertEqual(res["matched_maintenance"], 1)

    def test_identity_only_override_applies_to_stats_session(self):
        import stats_collector
        import profiles_db

        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF532M",
                    "model_name": "Jura E8 (NA)",
                    "article_number": "15364",
                    "serial_number": "20240501009999",
                    "market_region": "US",
                    "products": [],
                    "maintenance": [],
                })
                sess = stats_collector.JuraStatsSession(port_name="DEMO")
                sess.ef_code = "EF532M"
                sess.model_family = "Generic E8 (EU)"
                sess.telemetry["article_number"] = "15000"
                applied = sess.apply_local_offset_override()
                self.assertTrue(applied)
                summary = sess.get_structured_summary()
                self.assertEqual(summary["machine_model"], "Jura E8 (NA)")
                self.assertEqual(summary["article_number"], "15364")
                self.assertEqual(summary["serial_number"], "20240501009999")
                self.assertEqual(summary["market_region"], "US")

    def test_sync_community_calibrations_harvester(self):
        from contrib import sync_community_calibrations

        with tempfile.TemporaryDirectory() as td:
            models_dir = os.path.join(td, "models")
            issue_file = os.path.join(td, "issues.json")
            patch_obj = {
                "schema": "spectra.offset_patch.v1",
                "identity": {
                    "ef_code": "EF999M",
                    "model_name": "Z10 (NA)",
                    "article_number": "15501",
                    "market_region": "US",
                },
                "override": {
                    "ef_code": "EF999M",
                    "model_name": "Z10 (NA)",
                    "article_number": "15501",
                    "market_region": "US",
                    "products": [{"name": "Espresso", "addr": 1, "addr_hex": "0x0001", "joe_count": 321}],
                    "maintenance": [{"name": "Cleaning", "addr": 8, "addr_hex": "0x0008", "joe_count": 9}],
                },
                "eeprom_words": {"0x0001": 321, "0x0008": 9},
            }
            issues = [
                {
                    "number": 42,
                    "title": "[Offset Fix + Capture] Z10 (NA) (Article 15501)",
                    "body": "### Automated Harvesting Payload\n```json\n" + json.dumps(patch_obj) + "\n```",
                }
            ]
            with open(issue_file, "w", encoding="utf-8") as f:
                json.dump(issues, f)

            res = sync_community_calibrations.sync_calibrations(
                models_dir=models_dir,
                apply_changes=True,
                input_file=issue_file,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["verified_calibrations"], 1)
            self.assertEqual(len(res["updated_files"]), 1)
            with open(res["updated_files"][0], "r", encoding="utf-8") as f:
                spec = json.load(f)
            self.assertEqual(spec["ef_code"], "EF999M")
            self.assertIn("15501", spec["article_numbers"])
            self.assertEqual(spec["market_regions"], ["US"])
            self.assertEqual(spec["verified_offsets"]["products"][0]["addr_hex"], "0x0001")

    def test_community_calibration_harvester_create_pr_workflow(self):
        import base64
        from contrib import sync_community_calibrations as sync_mod

        with tempfile.TemporaryDirectory() as td:
            models_dir = os.path.join(td, "models")
            issue_file = os.path.join(td, "issue.json")
            patch_obj = {
                "schema": "spectra.offset_patch.v1",
                "identity": {
                    "ef_code": "EF999M",
                    "model_name": "Jura Z10 (NA)",
                    "article_number": "15501",
                    "market_region": "US",
                },
                "override": {
                    "ef_code": "EF999M",
                    "model_name": "Jura Z10 (NA)",
                    "article_number": "15501",
                    "market_region": "US",
                    "products": [{"name": "Espresso", "addr": 1, "addr_hex": "0x0001", "joe_count": 210}],
                    "maintenance": [{"name": "Cleaning", "addr": 8, "addr_hex": "0x0008", "joe_count": 5}],
                },
                "eeprom_words": {"0x0001": 210, "0x0008": 5},
            }
            issue_payload = {
                "number": 7,
                "title": "[Offset Fix + Capture] Jura Z10 (NA) (15501)",
                "body": "```json\n" + json.dumps(patch_obj) + "\n```",
            }
            with open(issue_file, "w", encoding="utf-8") as f:
                json.dump(issue_payload, f)

            api_calls = []

            def fake_api(method, url, token=None, payload=None):
                api_calls.append((method, url, payload))
                if method == "GET" and url.endswith("/git/ref/heads/main"):
                    return {"object": {"sha": "abc1234567890"}}
                if method == "GET" and "/git/ref/heads/calibrations/" in url:
                    raise RuntimeError("404 Not Found")
                if method == "POST" and url.endswith("/git/refs"):
                    return {"ref": payload["ref"]}
                if method == "GET" and "/contents/docs/models/EF999M_Jura_Z10_NA.json?" in url:
                    raise RuntimeError("404 Not Found")
                if method == "PUT" and url.endswith("/contents/docs/models/EF999M_Jura_Z10_NA.json"):
                    return {"content": {"path": "docs/models/EF999M_Jura_Z10_NA.json"}}
                if method == "GET" and "/pulls?state=open" in url:
                    return []
                if method == "POST" and url.endswith("/pulls"):
                    return {"number": 42, "html_url": "https://github.com/Pr0xyA-91/spectra/pull/42"}
                if method == "POST" and url.endswith("/issues/7/comments"):
                    return {"id": 999}
                raise AssertionError(f"Unexpected GitHub API call: {method} {url}")

            with patch.object(sync_mod, "_github_api_request", side_effect=fake_api):
                res = sync_mod.sync_calibrations(
                    repo="Pr0xyA-91/spectra-captures",
                    models_dir=models_dir,
                    apply_changes=False,
                    input_file=issue_file,
                    token="ghp_test_token",
                    create_pr=True,
                    pr_repo="Pr0xyA-91/spectra",
                    base_branch="main",
                    comment_issues=True,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["verified_calibrations"], 1)
            self.assertTrue(res["pull_request"]["created"])
            self.assertEqual(res["pull_request"]["pr_number"], 42)
            self.assertTrue(res["pull_request"]["pr_url"].endswith("/pull/42"))

            put_calls = [c for c in api_calls if c[0] == "PUT" and c[1].endswith("/contents/docs/models/EF999M_Jura_Z10_NA.json")]
            self.assertEqual(len(put_calls), 1)
            committed_spec = json.loads(base64.b64decode(put_calls[0][2]["content"]).decode("utf-8"))
            self.assertEqual(committed_spec["ef_code"], "EF999M")
            self.assertIn("15501", committed_spec["article_numbers"])

            pr_calls = [c for c in api_calls if c[0] == "POST" and c[1].endswith("/pulls")]
            self.assertEqual(len(pr_calls), 1)
            self.assertIn("Refs Pr0xyA-91/spectra-captures#7", pr_calls[0][2]["body"])

            comment_calls = [c for c in api_calls if c[0] == "POST" and c[1].endswith("/issues/7/comments")]
            self.assertEqual(len(comment_calls), 1)
            self.assertIn("[SPECTRA-PR-LINKED]", comment_calls[0][2]["body"])

            # Verify remote issues already linked with [SPECTRA-PR-LINKED] are skipped cleanly
            with patch.object(sync_mod, "_fetch_github_issues", return_value=[issue_payload]), patch.object(
                sync_mod, "_issue_has_pr_marker", return_value=True
            ):
                skip_res = sync_mod.sync_calibrations(
                    repo="Pr0xyA-91/spectra-captures",
                    models_dir=models_dir,
                    apply_changes=False,
                    token="ghp_test_token",
                    create_pr=True,
                )
            self.assertEqual(skip_res["verified_calibrations"], 0)
            self.assertEqual(skip_res["skipped"][0]["issue"], 7)
            self.assertEqual(skip_res["skipped"][0]["reason"], "Already linked to a calibration PR")
            self.assertNotIn("pull_request", skip_res)

    def test_non_coffee_products_excluded_from_total_cups(self):
        import stats_collector
        import profiles_db

        # Verify helper classification rules
        self.assertTrue(stats_collector.is_non_coffee_product("Hot Water"))
        self.assertTrue(stats_collector.is_non_coffee_product("Portion of milk"))
        self.assertTrue(stats_collector.is_non_coffee_product("Milk Foam"))
        self.assertTrue(stats_collector.is_non_coffee_product("Steam"))
        self.assertFalse(stats_collector.is_non_coffee_product("Cappuccino"))
        self.assertFalse(stats_collector.is_non_coffee_product("Latte Macchiato"))
        self.assertFalse(stats_collector.is_non_coffee_product("Espresso"))
        self.assertFalse(stats_collector.is_non_coffee_product("2x Coffee"))

        # Verify apply_local_offset_override excludes steam/milk/water from total_cups
        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF535M",
                    "model_name": "WE8 Test",
                    "products": [
                        {"code": 2, "name": "Espresso", "addr": 1, "is_double": False},
                        {"code": 19, "name": "2x Coffee", "addr": 2, "is_double": True},
                        {"code": 4, "name": "Cappuccino", "addr": 3, "is_double": False},
                        {"code": 7, "name": "Latte Macchiato", "addr": 4, "is_double": False},
                        {"code": 10, "name": "Portion of milk", "addr": 5, "is_double": False},
                        {"code": 8, "name": "Milk Foam", "addr": 6, "is_double": False},
                        {"code": 13, "name": "Hot Water", "addr": 7, "is_double": False},
                        {"code": 25, "name": "Steam", "addr": 8, "is_double": False},
                    ],
                    "maintenance": [],
                })
                sess = stats_collector.JuraStatsSession(port_name="DEMO")
                sess.ef_code = "EF535M"
                sess.model_family = "WE8 Test"
                fake_eeprom = {1: 100, 2: 50, 3: 30, 4: 20, 5: 40, 6: 15, 7: 25, 8: 10}
                applied = sess.apply_local_offset_override(eeprom=fake_eeprom)
                self.assertTrue(applied)
                # total_preparations = 100+50+30+20+40+15+25+10 = 290
                self.assertEqual(sess.total_preparations, 290)
                # total_cups = Espresso(100) + 2xCoffee(50*2) + Capp(30) + Latte(20) = 250 (excludes 40+15+25+10)
                self.assertEqual(sess.total_cups, 250)

    def test_http_offsets_apply_local_and_overrides_endpoints(self):
        import threading
        import urllib.request
        import profiles_db
        import web_server

        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            orig_cache = web_server._last_stats_cache
            orig_sess = web_server._active_session
            httpd = web_server.ThreadingHTTPServer(("127.0.0.1", 0), web_server.SpectraApiHandler)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                web_server._active_session = None
                web_server._last_stats_cache = {"ef_code": "EF532M", "machine_model": "Generic E8"}
                with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                    payload = json.dumps({
                        "override": {
                            "ef_code": "EF532M",
                            "model_name": "Jura E8 (NA)",
                            "article_number": "15364",
                            "products": [
                                {"code": 1, "name": "Espresso", "addr": 1, "eeprom_val": 42, "is_double": False},
                                {"code": 13, "name": "Hot Water", "addr": 2, "eeprom_val": 8, "is_double": False},
                            ],
                            "maintenance": [
                                {"name": "Cleaning", "addr": 8, "eeprom_val": 3},
                            ],
                        }
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/offsets/apply_local",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        res = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(res["success"])
                    self.assertEqual(res["saved_key"], "EF532M:15364")
                    self.assertEqual(res["updated_stats"]["machine_model"], "Jura E8 (NA)")
                    self.assertEqual(res["updated_stats"]["total_preparations"], 50)
                    self.assertEqual(res["updated_stats"]["total_cups"], 42)

                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/offsets/overrides", timeout=5) as resp:
                        ov_list = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ov_list["success"])
                    self.assertIn("EF532M:15364", ov_list["overrides"])

                    del_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/offsets/delete",
                        data=json.dumps({"key": "EF532M:15364"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(del_req, timeout=5) as resp:
                        del_res = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(del_res["success"])
                    self.assertTrue(del_res["removed"])
            finally:
                web_server._last_stats_cache = orig_cache
                web_server._active_session = orig_sess
                httpd.shutdown()
                httpd.server_close()


class TestLlamaCpuFallback(unittest.TestCase):
    def test_cpu_fallback_disables_vulkan_device_fit_and_mmproj_offload(self):
        from spectra_hmi.llama_service import HmiLlamaMixin

        launched_cmds = []

        class _FakeProc:
            def __init__(self, rc):
                self._rc = rc
                self.returncode = rc

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0
                self.returncode = 0

            def wait(self, timeout=None):
                return self._rc

        def _fake_popen(cmd, **kwargs):
            launched_cmds.append(list(cmd))
            # First attempt (-ngl auto) exits early simulating unsupported Vulkan iGPU
            if len(launched_cmds) == 1:
                return _FakeProc(rc=1)
            return _FakeProc(rc=None)

        fake_models = [{
            "id": "gemma3:4b",
            "gguf_path": "/tmp/fake-gemma3.gguf",
            "mmproj_path": "/tmp/fake-mmproj.gguf",
        }]

        prev_unsupported = getattr(HmiLlamaMixin, "_vulkan_runtime_unsupported", False)
        HmiLlamaMixin._vulkan_runtime_unsupported = False
        HmiLlamaMixin._llama_process = None
        HmiLlamaMixin._active_llama_model = ""
        HmiLlamaMixin._active_llama_ctx = 0
        try:
            with tempfile.TemporaryDirectory() as td, \
                patch.object(HmiLlamaMixin, "get_llama_base_dir", return_value=td), \
                patch.object(HmiLlamaMixin, "list_installed_models_detailed", return_value=(fake_models, [])), \
                patch.object(HmiLlamaMixin, "find_llama_server_binary", return_value="/tmp/llama-server"), \
                patch.object(HmiLlamaMixin, "detect_vulkan_available", return_value=True), \
                patch.object(HmiLlamaMixin, "_probe_llama_health", side_effect=[
                    (False, "offline"),  # re-adopt check
                    (False, "offline"),  # stop_llama_server orphan check
                    (True, "ok"),        # health check on CPU fallback
                ]), \
                patch("subprocess.Popen", side_effect=_fake_popen):
                ok, msg = HmiLlamaMixin.ensure_model_loaded("gemma3:4b", ctx_size=4096, threads=2, timeout=5.0)

            self.assertTrue(ok, msg)
            self.assertEqual(msg, "STARTED (ngl=0)")
            self.assertEqual(len(launched_cmds), 2)
            # First attempt uses -ngl auto without CPU-only flags, with bounded --reasoning-budget
            self.assertIn("auto", launched_cmds[0])
            self.assertIn("--reasoning-budget", launched_cmds[0])
            self.assertEqual(launched_cmds[0][launched_cmds[0].index("--reasoning-budget") + 1], "1024")
            self.assertNotIn("--device", launched_cmds[0])
            self.assertNotIn("--no-mmproj-offload", launched_cmds[0])
            # Second attempt (-ngl 0) explicitly disables Vulkan device, --fit, and mmproj GPU offload
            cpu_cmd = launched_cmds[1]
            self.assertIn("-ngl", cpu_cmd)
            self.assertEqual(cpu_cmd[cpu_cmd.index("-ngl") + 1], "0")
            self.assertIn("--reasoning-budget", cpu_cmd)
            self.assertEqual(cpu_cmd[cpu_cmd.index("--reasoning-budget") + 1], "1024")
            self.assertIn("--device", cpu_cmd)
            self.assertEqual(cpu_cmd[cpu_cmd.index("--device") + 1], "none")
            self.assertIn("--fit", cpu_cmd)
            self.assertEqual(cpu_cmd[cpu_cmd.index("--fit") + 1], "off")
            self.assertIn("--no-mmproj-offload", cpu_cmd)
            self.assertTrue(getattr(HmiLlamaMixin, "_vulkan_runtime_unsupported", False))
        finally:
            HmiLlamaMixin.stop_llama_server()
            HmiLlamaMixin._vulkan_runtime_unsupported = prev_unsupported

    def test_local_ai_benchmark_persists_speed_and_recommendation(self):
        fake_resp = {
            "choices": [{"message": {"content": '{"status":"ok","summary":"nominal"}'}}],
            "timings": {"predicted_n": 32, "prompt_n": 28, "predicted_per_second": 3.4, "prompt_per_second": 21.5},
        }
        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "ai_config.json")
            orig_benches = dict(spectra_ai._benchmarks)
            try:
                spectra_ai._benchmarks.clear()
                with patch.object(spectra_ai, "AI_CONFIG_FILE", cfg_path), \
                    patch.object(hmi_inspector.KalermHmiInspector, "list_installed_models_detailed", return_value=([{"id": "gemma4:e2b"}], [])), \
                    patch.object(hmi_inspector.KalermHmiInspector, "find_llama_server_binary", return_value="/tmp/llama-server"), \
                    patch.object(hmi_inspector.KalermHmiInspector, "get_ai_system_status", return_value={"hardware": {"recommended_threads": 2}}), \
                    patch.object(hmi_inspector.KalermHmiInspector, "ensure_model_loaded", return_value=(True, "STARTED (ngl=0)")), \
                    patch.object(hmi_inspector.KalermHmiInspector, "stop_llama_server", return_value={"status": "STOPPED"}), \
                    patch("urllib.request.urlopen", return_value=_FakeHttpResponse(fake_resp)):
                    res = spectra_ai.run_local_ai_benchmark("gemma4:e2b")

                self.assertTrue(res["success"], res)
                b = res["benchmark"]
                self.assertEqual(b["speed_tier"], "slow")
                self.assertEqual(b["recommended_wall_time_sec"], 600)
                self.assertAlmostEqual(b["tok_per_sec"], 3.4, places=1)
                self.assertTrue(os.path.isfile(cfg_path))
                with open(cfg_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertIn("gemma4:e2b", saved.get("benchmarks", {}))
            finally:
                spectra_ai._benchmarks.clear()
                spectra_ai._benchmarks.update(orig_benches)

    def test_query_llama_json_soft_time_limit_continues_without_hard_abort(self):
        """Exceeding soft limit flags time_limit_exceeded for the UI modal without aborting inference."""
        import time as _time

        class _SlowStreamResp:
            status = 200

            def __init__(self):
                self._lines = [
                    b'data: {"choices":[{"delta":{"content":"{\\"status\\":"}}]}\n',
                    b'data: {"choices":[{"delta":{"content":"\\"ok\\"}"}}]}\n',
                    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
                ]
                self._idx = 0

            def readline(self, _n=-1):
                if self._idx == 0:
                    _time.sleep(0.12)
                if self._idx < len(self._lines):
                    out = self._lines[self._idx]
                    self._idx += 1
                    return out
                return b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        seen_urlopen_timeout = {}

        def _fake_urlopen(req, timeout=None):
            seen_urlopen_timeout["timeout"] = timeout
            return _SlowStreamResp()

        spectra_ai.set_ai_enabled(True, model="gemma4:e4b")
        spectra_ai.update_task_progress(active=True, task_id="test_soft_limit", task_label="Test Soft Limit", model="gemma4:e4b")
        try:
            with patch.object(
                hmi_inspector.KalermHmiInspector,
                "get_ai_system_status",
                return_value={"hardware": {"recommended_threads": 2, "tier": "BALANCED_CPU", "gpu": {}}, "runtime": {"available": True}},
            ), patch.object(
                hmi_inspector.KalermHmiInspector,
                "ensure_model_loaded",
                return_value=(True, "READY"),
            ), patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                parsed, err = spectra_ai._query_llama_json(
                    "Return ok",
                    "gemma4:e4b",
                    max_wall_time=0.04,
                )

            self.assertIsNone(err)
            self.assertEqual(parsed, {"status": "ok"})
            self.assertIsNone(seen_urlopen_timeout.get("timeout"))
            progress = spectra_ai.get_task_progress()
            self.assertTrue(progress.get("time_limit_exceeded"))
            self.assertIn("Slow hardware detected", progress.get("slow_warning", ""))
        finally:
            spectra_ai.update_task_progress(active=False)

    def test_legacy_jura_stats_txt_calibration_skips_ai_text_and_rejects_zero_hallucinations(self):
        """Legacy Jura Statistics UTF-16LE `.txt` exports parse deterministically without AI text misreads."""
        legacy_txt = (
            "Statistics software - List of statistics: Actual read from appliance\r\n"
            "\r\n"
            "PRODUCTION DATA:\r\n"
            "15008 IMPRESSA F505 Fust Aroma+ Platin CH 230V/50Hz\r\n"
            "EF513 V01.18 Software version Main:\r\n"
            "   44550     Appliance number:\r\n"
            "18.12.2014   Date of production:\r\n"
            "     351     Serial number:\r\n"
            "\r\n"
            "CUSTOMER SETTINGS:\r\n"
            "1 Espresso\r\n"
            "     150     Water quantity (ml):\r\n"
            "1 Coffee\r\n"
            "     220     Water quantity (ml):\r\n"
            "\r\n"
            "COFFEE PREPARATIONS:\r\n"
            "    1750     Product 1 Cup Espresso:\r\n"
            "      15     Product 2 Cups Espressi:\r\n"
            "    7452     Product 1 Cup Coffee:\r\n"
            "      13     Product 2 Cups Coffees:\r\n"
            "       0     Product Ground coffee:\r\n"
            "    9230     Total Coffee preparations:\r\n"
            "    1750     Customer 1 Cup Espresso:\r\n"
            "\r\n"
            "WATER/STEAM PREPARATIONS:\r\n"
            "    6987     Total hot-water preparations:\r\n"
            "    2687     Total Hot water (min):\r\n"
            "       6     Total preparations Milk / Frothed milk:\r\n"
            "\r\n"
            "DESCALINGS:\r\n"
            "      55     Total Descalings:\r\n"
            "     350     Total Descaling agent used (dl):\r\n"
            "\r\n"
            "CLEANINGS:\r\n"
            "      88     Total Cleanings:\r\n"
            "      66     Total preparations since last cleaning:\r\n"
            "\r\n"
            "OPERATIONAL DATA:\r\n"
            "   13292     Total Rinses:\r\n"
            "\r\n"
            "FILTER  INTERNAL/EXTERNAL:\r\n"
            "       0     Total filter changes:\r\n"
        )
        # Simulate UTF-16LE file erroneously decoded with NUL bytes intact
        utf16_corrupted = legacy_txt.encode("utf-16").decode("utf-8", errors="replace")

        fake_eeprom = {
            0x0000: 1750,
            0x0001: 15,
            0x0002: 7452,
            0x0003: 13,
            0x0004: 6987,
            0x0005: 6,
            0x0007: 55,
            0x0008: 88,
            0x0009: 13292,
            0x001B: 1,
            0x00B1: 1,
            0x0050: 0,
        }
        ai_cal_reply = {
            "products": [
                {"name": "1 Cup Espresso", "addr": "0x0000", "is_double": False, "reason": "bank"},
                {"name": "2 Cups Espressi", "addr": "0x0001", "is_double": True, "reason": "bank"},
                {"name": "1 Cup Coffee", "addr": "0x0002", "is_double": False, "reason": "bank"},
                {"name": "2 Cups Coffees", "addr": "0x0003", "is_double": True, "reason": "bank"},
                {"name": "Hot Water", "addr": "0x0004", "is_double": False, "reason": "bank"},
                {"name": "Milk / Frothed milk", "addr": "0x0005", "is_double": False, "reason": "bank"},
                {"name": "Ground coffee", "addr": "0x0050", "is_double": False, "reason": "zero hallucination"},
            ],
            "maintenance": [
                {"name": "Descalings", "addr": "0x0007", "reason": "maint"},
                {"name": "Cleanings", "addr": "0x0008", "reason": "maint"},
                {"name": "Rinses", "addr": "0x0009", "reason": "maint"},
                {"name": "Filter", "addr": "0x0050", "reason": "zero hallucination"},
            ],
            "maintenance_pct": [
                {"name": "Filter", "addr": "0x0050", "byte": "low", "reason": "zero pct hallucination"},
            ],
            "notes": "Calibrated F505 legacy stats.",
        }

        with patch.object(
            spectra_ai,
            "_resolve_active_model",
            return_value=(True, "gemma4:e2b", None),
        ), patch.object(
            spectra_ai,
            "is_cancel_requested",
            return_value=False,
        ), patch.object(
            spectra_ai,
            "extract_joe_from_text_with_ai",
            side_effect=AssertionError("AI text extraction should be skipped for structured legacy Jura .txt"),
        ), patch.object(
            spectra_ai,
            "_query_llama_json",
            return_value=(ai_cal_reply, ""),
        ), patch.object(spectra_ai, "_maybe_auto_unload"):
            res = spectra_ai.calibrate_offsets_from_upload(
                eeprom_words={f"0x{k:04X}": v for k, v in fake_eeprom.items()},
                file_name="roman_F505.txt",
                csv_text=utf16_corrupted,
                ty_str="EF513 V01.18",
                model="gemma4:e2b",
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["extraction_source"], "legacy_jura_txt")
        self.assertEqual(res["detected_identity"]["article_number"], "15008")
        self.assertEqual(res["detected_identity"]["serial_number"], "20141218044550")
        self.assertEqual(res["detected_identity"]["market_region"], "CH")
        self.assertIn("IMPRESSA F505", res["detected_identity"]["model_name"])
        prod_by_name = {p["name"]: p for p in res["override"]["products"]}
        self.assertEqual(prod_by_name["1 Cup Espresso"]["joe_count"], 1750)
        self.assertEqual(prod_by_name["1 Cup Espresso"]["addr"], 0x0000)
        self.assertEqual(prod_by_name["1 Cup Coffee"]["joe_count"], 7452)
        self.assertEqual(prod_by_name["Hot Water"]["joe_count"], 6987)
        self.assertTrue(prod_by_name["2 Cups Espressi"]["is_double"])
        self.assertNotIn("Ground coffee", prod_by_name)
        maint_by_name = {m["name"]: m for m in res["override"]["maintenance"]}
        self.assertEqual(maint_by_name["Descalings"]["joe_count"], 55)
        self.assertEqual(maint_by_name["Cleanings"]["joe_count"], 88)
        self.assertEqual(maint_by_name["Rinses"]["joe_count"], 13292)
        self.assertNotIn("Filter", maint_by_name)
        self.assertEqual(res["override"]["maintenance_pct"], [])

    def test_unreadable_source_files_rejected_and_serial_mismatch_warned(self):
        """Binary/corrupted files fail fast without LLM; serial mismatch emits warning."""
        # 1. Binary PDF rejected before LLM
        with patch.object(
            spectra_ai,
            "extract_joe_from_text_with_ai",
            side_effect=AssertionError("LLM must not run on unreadable binary file"),
        ):
            res_pdf = spectra_ai.calibrate_offsets_from_upload(
                eeprom_words={"0x0001": 100},
                file_name="report.pdf",
                csv_text="%PDF-1.7\n\x00\x01\x02binary",
                ty_str="EF513 V01.18",
            )
        self.assertFalse(res_pdf["success"])
        self.assertTrue(res_pdf.get("unreadable_source"))
        self.assertIn("Source file cannot be read", res_pdf["error"])

        # 2. Trivial-only counts (<= 1) rejected cleanly
        res_trivial = spectra_ai.calibrate_offsets_from_upload(
            eeprom_words={"0x0001": 1},
            file_name="bad.csv",
            csv_text="Model Name;Jura F505\nProduct Counter\nEspresso;1\nCoffee;0\n",
            ty_str="EF513 V01.18",
        )
        self.assertFalse(res_trivial["success"])
        self.assertTrue(res_trivial.get("unreadable_source"))
        self.assertIn("trivial counter values", res_trivial["error"])

        # 3. Serial mismatch warning when uploaded legacy .txt serial != connected machine serial
        legacy_txt = (
            "Statistics software - List of statistics: Actual read from appliance\n"
            "PRODUCTION DATA:\n"
            "15008 IMPRESSA F505 CH 230V/50Hz\n"
            "   44550     Appliance number:\n"
            "18.12.2014   Date of production:\n"
            "COFFEE PREPARATIONS:\n"
            "    1750     Product 1 Cup Espresso:\n"
        )
        with patch.object(
            spectra_ai,
            "_resolve_active_model",
            return_value=(True, "gemma4:e2b", None),
        ), patch.object(
            spectra_ai,
            "is_cancel_requested",
            return_value=False,
        ), patch.object(
            spectra_ai,
            "_query_llama_json",
            return_value=({"products": [{"name": "1 Cup Espresso", "addr": "0x0181"}], "maintenance": [], "maintenance_pct": []}, ""),
        ), patch.object(spectra_ai, "_maybe_auto_unload"):
            res_mm = spectra_ai.calibrate_offsets_from_upload(
                eeprom_words={"0x0181": 1750},
                file_name="other_machine.txt",
                csv_text=legacy_txt,
                ty_str="EF513 V01.18",
                current_stats={"serial_number": "20190101012345"},
            )
        self.assertTrue(res_mm["success"])
        self.assertTrue(res_mm.get("serial_mismatch"))
        self.assertTrue(any("20141218044550" in w and "20190101012345" in w for w in res_mm.get("warnings", [])))

        # 4. Hardware-decoded 14-digit serial is preserved over model-wide EF override
        import stats_collector
        import profiles_db
        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF513",
                    "model_name": "IMPRESSA F505",
                    "article_number": "15008",
                    "serial_number": "20141218044550",
                    "products": [],
                    "maintenance": [],
                })
                sess = stats_collector.JuraStatsSession(port_name="DEMO")
                sess.ef_code = "EF513"
                sess.telemetry["serial_number"] = "20190101012345"
                sess.telemetry["serial_read_status"] = "ok"
                sess.apply_local_offset_override()
                summary = sess.get_structured_summary()
                self.assertEqual(summary["serial_number"], "20190101012345")
                self.assertEqual(summary["serial_read_status"], "ok")

    def test_legacy_jura_stats_txt_parses_digit_leading_beverages_without_product_prefix(self):
        """Legacy Jura .txt coffee rows like '1 Cup Latte Macchiato:' without 'Product ' prefix must parse intact."""
        import spectra_probe

        sample_txt = (
            "Statistics software - List of statistics: Actual read from appliance\r\n"
            "\r\n"
            "PRODUCTION DATA:\r\n"
            "13526 ENA 9 One Touch Metallic EU 230V/50Hz\r\n"
            "EF515 V01.33 Software version Main:\r\n"
            "   12345     Appliance number:\r\n"
            "01.02.2015   Date of production:\r\n"
            "\r\n"
            "COFFEE PREPARATIONS:\r\n"
            "    5587     Total Coffee preparations:\r\n"
            "      23     1 Cup Aroma-Boost:\r\n"
            "       0     Product 2 Cups Espressi:\r\n"
            "    4372     Product 1 Cup Coffee:\r\n"
            "     159     Product 2 Cups Coffees:\r\n"
            "     863     Product 1 Cup Cappuccino:\r\n"
            "     165     1 Cup Latte Macchiato:\r\n"
            "       5     Product Ground coffee:\r\n"
            "   12331     Total coffee water incl. rinses (dl):\r\n"
            "    5587     Number of preparations since last intervention:\r\n"
            "     165     Customer 1 Cup Latte Macchiato:\r\n"
            "\r\n"
            "WATER/STEAM PREPARATIONS:\r\n"
            "     514     Total Milk / Frothed milk (min):\r\n"
            "     103     Total Hot water (min):\r\n"
            "\r\n"
            "DESCALINGS:\r\n"
            "       9     Total Descalings:\r\n"
            "CLEANINGS:\r\n"
            "      32     Total Cleanings:\r\n"
            "OPERATIONAL DATA:\r\n"
            "    8261     Total Rinses:\r\n"
            "FILTER  INTERNAL/EXTERNAL:\r\n"
            "      21     Total filter changes:\r\n"
        )
        parsed = spectra_probe.parse_joe_csv_text(sample_txt)
        self.assertEqual(parsed["format"], "legacy_jura_stats_txt")
        self.assertEqual(parsed["total_products"], 5587)
        self.assertEqual(
            parsed["products"],
            {
                "1 Cup Aroma-Boost": 23,
                "2 Cups Espressi": 0,
                "1 Cup Coffee": 4372,
                "2 Cups Coffees": 159,
                "1 Cup Cappuccino": 863,
                "1 Cup Latte Macchiato": 165,
                "Ground coffee": 5,
            },
        )
        self.assertEqual(sum(parsed["products"].values()), 5587)
        self.assertEqual(
            parsed["maintenance"],
            {"Descalings": 9, "Cleanings": 32, "Rinses": 8261, "Filter": 21},
        )


if __name__ == "__main__":
    unittest.main()
