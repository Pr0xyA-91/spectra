#!/usr/bin/env python3
"""End-to-end smoke tests against an in-process mock llama-server over real loopback HTTP."""

import base64
import http.server
import json
import os
import socketserver
import tempfile
import threading
import unittest
import urllib.request
from unittest.mock import patch

import hmi_inspector
import spectra_ai
from spectra_hmi.llama_service import HmiLlamaMixin

# Minimal valid 1x1 PNG
_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


class _MockLlamaHandler(http.server.BaseHTTPRequestHandler):
    recorded_requests = []

    def log_message(self, format, *args):
        return  # quiet

    def do_GET(self):
        if self.path == "/health":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/v1/models":
            body = json.dumps({"data": [{"id": "gemma-4-E2B-it-Q4_K_M.gguf"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        req_json = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.recorded_requests.append(req_json)

        stream = bool(req_json.get("stream"))
        enable_thinking = bool((req_json.get("chat_template_kwargs") or {}).get("enable_thinking"))
        user_msg = (req_json.get("messages") or [{}])[-1].get("content", "")
        prompt_text = user_msg if isinstance(user_msg, str) else json.dumps(user_msg)

        if not stream:
            # Benchmark response
            resp_obj = {
                "choices": [
                    {"message": {"content": '{"status":"ok","summary":"Nominal thermoblock."}'}}
                ],
                "usage": {"prompt_tokens": 28, "completion_tokens": 32},
                "timings": {
                    "predicted_n": 32,
                    "prompt_n": 28,
                    "predicted_per_second": 14.5,
                    "prompt_per_second": 62.0,
                },
            }
            body = json.dumps(resp_obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Choose structured JSON payload based on prompt
        if "type-plate" in prompt_text or "workshop photo" in prompt_text:
            payload_obj = {
                "detected_type": "type_plate",
                "extracted_identity": {"model_name": "Jura E8", "article_number": "15355"},
                "transcription": "Type 763 / 15355",
                "summary": "Type plate for Jura E8.",
                "recommended_actions": ["Verify EF533M profile."],
            }
        elif "diff" in prompt_text.lower() or "changed registers" in prompt_text.lower():
            payload_obj = {
                "summary": "Brew counter incremented by 1.",
                "hypotheses": [{"addr": "0x0000", "meaning": "Espresso counter", "confidence": "high"}],
                "next_steps": ["Run a second brew to confirm."],
            }
        elif "telemetry" in prompt_text.lower() or "thermoblock" in prompt_text.lower():
            payload_obj = {
                "overall_status": "nominal",
                "anomalies": [],
                "summary": "Thermoblock temperature curve is stable.",
                "recommended_checks": ["No action needed."],
            }
        elif "customer" in prompt_text.lower():
            payload_obj = {
                "headline": "Machine in good working order",
                "summary": "Routine descaling recommended soon.",
                "completed_checks": ["Thermoblock nominal"],
                "recommendations": ["Descale within 30 days"],
            }
        else:
            payload_obj = {
                "severity": "low",
                "summary": "Brew unit counters and sensors are nominal.",
                "root_causes": ["Normal wear"],
                "recommended_checks": ["Inspect brew unit seals"],
            }

        json_text = json.dumps(payload_obj)
        chunks = []
        if enable_thinking:
            chunks.append({"choices": [{"delta": {"reasoning_content": "Analyzing Jura telemetry..."}}]})
            chunks.append({"choices": [{"delta": {"reasoning_content": " Formatting JSON."}}]})
        mid = len(json_text) // 2
        chunks.append({"choices": [{"delta": {"content": json_text[:mid]}}]})
        chunks.append({"choices": [{"delta": {"content": json_text[mid:]}}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for ch in chunks:
            line = f"data: {json.dumps(ch)}\n\n".encode("utf-8")
            self.wfile.write(line)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class TestAiEndToEndMockServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _ThreadingHTTPServer(("127.0.0.1", 0), _MockLlamaHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _MockLlamaHandler.recorded_requests.clear()
        self._orig_urlopen = urllib.request.urlopen

        def _redirect_urlopen(req, *args, **kwargs):
            if isinstance(req, urllib.request.Request):
                if "127.0.0.1:11435" in req.full_url:
                    req.full_url = req.full_url.replace("127.0.0.1:11435", f"127.0.0.1:{self.port}")
            elif isinstance(req, str) and "127.0.0.1:11435" in req:
                req = req.replace("127.0.0.1:11435", f"127.0.0.1:{self.port}")
            return self._orig_urlopen(req, *args, **kwargs)

        self._td = tempfile.TemporaryDirectory()
        self._patches = [
            patch("urllib.request.urlopen", side_effect=_redirect_urlopen),
            patch.object(spectra_ai, "AI_CONFIG_FILE", os.path.join(self._td.name, "ai_config.json")),
            patch.object(
                hmi_inspector.KalermHmiInspector,
                "list_installed_models_detailed",
                return_value=(
                    [{
                        "id": "gemma4:e2b",
                        "name": "gemma4:e2b",
                        "gguf_path": "/tmp/gemma-4-E2B-it-Q4_K_M.gguf",
                        "mmproj_path": "/tmp/mmproj.gguf",
                        "supports_vision": True,
                    }],
                    [],
                ),
            ),
            patch.object(hmi_inspector.KalermHmiInspector, "find_llama_server_binary", return_value="/tmp/llama-server"),
            patch.object(hmi_inspector.KalermHmiInspector, "ensure_model_loaded", return_value=(True, "ALREADY_RUNNING")),
            patch.object(hmi_inspector.KalermHmiInspector, "control_local_ai", return_value={"status": "STOPPED"}),
        ]
        for p in self._patches:
            p.start()

        spectra_ai.update_ai_config(model="gemma4:e2b", auto_unload=False, enable_reasoning=False)
        with spectra_ai._ai_lock:
            spectra_ai._ai_enabled = True
            spectra_ai._task_state["active"] = False
            spectra_ai._task_state["cancel_requested"] = False

    def tearDown(self):
        with spectra_ai._ai_lock:
            spectra_ai._ai_enabled = False
            spectra_ai._task_state["active"] = False
        for p in reversed(self._patches):
            p.stop()
        self._td.cleanup()

    def test_triage_with_reasoning_off_and_on(self):
        # Reasoning OFF
        res_off = spectra_ai.analyze_fault_triage(
            {"machine_model": "Jura E8", "ef_code": "EF533M", "total_preps": 4200},
            model="gemma4:e2b",
            lang="en",
        )
        self.assertTrue(res_off.get("success"), res_off)
        req_off = _MockLlamaHandler.recorded_requests[-1]
        self.assertFalse(req_off["chat_template_kwargs"]["enable_thinking"])

        # Reasoning ON -> must enable thinking & add +1024 token headroom
        spectra_ai.update_ai_config(enable_reasoning=True)
        res_on = spectra_ai.analyze_fault_triage(
            {"machine_model": "Jura E8", "ef_code": "EF533M", "total_preps": 4200},
            model="gemma4:e2b",
            lang="en",
        )
        self.assertTrue(res_on.get("success"), res_on)
        req_on = _MockLlamaHandler.recorded_requests[-1]
        self.assertTrue(req_on["chat_template_kwargs"]["enable_thinking"])
        self.assertGreaterEqual(req_on["max_tokens"], req_off["max_tokens"] + 1024)

    def test_customer_summary_benchmark_diff_telemetry_and_photo(self):
        sum_res = spectra_ai.generate_customer_service_summary(
            {"machine_model": "Jura E8", "total_preps": 4200},
            health_score=92,
            model="gemma4:e2b",
        )
        self.assertTrue(sum_res.get("success"), sum_res)

        bench_res = spectra_ai.run_local_ai_benchmark(model="gemma4:e2b")
        self.assertTrue(bench_res.get("success"), bench_res)
        self.assertEqual(bench_res["benchmark"]["speed_tier"], "moderate")

        diff_res = spectra_ai.explain_eeprom_diff(
            [{"addr": "0x0000", "old_val": 10, "new_val": 11, "delta": 1}],
            user_action="Brewed 1 espresso",
            model="gemma4:e2b",
        )
        self.assertTrue(diff_res.get("success"), diff_res)

        telem_res = spectra_ai.analyze_telemetry_anomalies(
            [{"ts": "12:00:00", "tb1": 92.5, "flow": 12}],
            sensors={"thermoblock_coffee_c": 92.5},
            model="gemma4:e2b",
        )
        self.assertTrue(telem_res.get("success"), telem_res)

        photo_ok = spectra_ai.analyze_workshop_photo(
            f"data:image/png;base64,{_TINY_PNG_B64}",
            mode="type_plate",
            model="gemma4:e2b",
        )
        self.assertTrue(photo_ok.get("success"), photo_ok)

        photo_bad = spectra_ai.analyze_workshop_photo(
            "data:text/html;base64,PGgxPmhpPC9oMT4=",
            mode="type_plate",
            model="gemma4:e2b",
        )
        self.assertFalse(photo_bad.get("success"))

    def test_engine_autoinstall_part_of_model_download_does_not_emit_completed(self):
        """When install_or_update_llama_engine runs inside a model pull, active must stay True."""
        with tempfile.TemporaryDirectory() as td:
            bin_dir = os.path.join(td, "bin")
            os.makedirs(bin_dir, exist_ok=True)
            fake_archive = os.path.join(td, "llama-b12927-bin-ubuntu-x64.tar.gz")
            import tarfile, io
            with tarfile.open(fake_archive, "w:gz") as tf:
                data = b"#!/bin/sh\necho ok\n"
                ti = tarfile.TarInfo("llama-server")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))

            cls = hmi_inspector.KalermHmiInspector
            with patch.object(cls, "get_llama_base_dir", return_value=td), \
                patch.object(cls, "get_llama_bin_dir", return_value=bin_dir), \
                patch.object(cls, "stop_llama_server", return_value={"status": "STOPPED"}), \
                patch.object(cls, "_download_file_resumable", return_value=(True, "OK")), \
                patch.object(
                    cls,
                    "_select_engine_asset",
                    return_value=(
                        "linux_x86_64_cpu",
                        {
                            "filename": "llama-b12927-bin-ubuntu-x64.tar.gz",
                            "url": "https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-ubuntu-x64.tar.gz",
                            "size": 100,
                            "sha256": "a" * 64,
                        },
                    ),
                ):
                res = cls.install_or_update_llama_engine(force=True, part_of_model_download=True)

            self.assertEqual(res.get("status"), "INSTALLED", res)
            dl = cls.get_ai_download_progress()
            self.assertTrue(dl.get("active"), "Download state must remain active for the subsequent GGUF pull")
            self.assertNotEqual(dl.get("status"), "COMPLETED")
            cls._update_dl_state(active=False, status="IDLE")


if __name__ == "__main__":
    unittest.main()
