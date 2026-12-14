#!/usr/bin/env python3
"""Unit tests for SPECTRA Guided Hardware Probe deterministic engine."""

import unittest

from spectra_mapper.guided_probe import (
    DEFAULT_PROBE_COMPONENTS,
    GuidedProbeSession,
    build_not_tracked_entry,
    build_sensor_map_entry,
    evaluate_sensor_rule,
    extract_probe_signals,
    get_component_meta,
    parse_live_frames_to_snapshot,
)


class _DummyMapper:
    """Minimal mock MemoryMapperEngine for extract_probe_signals testing."""

    def __init__(self, responses):
        self.responses = dict(responses)
        self.address_width = 4
        self.is_smart_connect = False

    def query_safe(self, cmd, timeout=1.0):
        return self.responses.get(cmd, "")


class TestGuidedProbeEngine(unittest.TestCase):
    def test_idle_noise_filtering_and_3_cycle_digital_isolation(self):
        session = GuidedProbeSession("drip_tray", target_cycles=3)

        # Idle frames: HZ_4 (thermoblock temp) drifts every poll, IC_0 bit 3 stays steady at 1
        idle_samples = [
            parse_live_frames_to_snapshot(
                hz_raw="hz:0100111,0000,0000,0000,03B0,03A0,0000,0000",
                ic_raw="ic:0008",
                cs_raw="cs:0001",
                r28_raw="re:0000",
            ),
            parse_live_frames_to_snapshot(
                hz_raw="hz:0100111,0000,0000,0000,03B1,03A0,0000,0000",
                ic_raw="ic:0008",
                cs_raw="cs:0001",
                r28_raw="re:0000",
            ),
            parse_live_frames_to_snapshot(
                hz_raw="hz:0100111,0000,0000,0000,03B3,03A1,0000,0000",
                ic_raw="ic:0008",
                cs_raw="cs:0001",
                r28_raw="re:0000",
            ),
        ]
        cal = session.calibrate_noise(idle_samples)
        self.assertTrue(cal["calibrated"])
        self.assertGreaterEqual(cal["noisy_bits"], 2)
        self.assertIn("HZ_4", session.digital_noise_mask)

        # 3 cycles: pulling drip tray clears IC_0.b3 (0008 -> 0000) and sets HZ_7.b8 (0000 -> 0100)
        for i in range(3):
            temp_hex = f"{0x03B0 + i:04X}"
            actuated = parse_live_frames_to_snapshot(
                hz_raw=f"hz:0100111,0000,0000,0000,{temp_hex},03A0,0000,0100",
                ic_raw="ic:0000",
                cs_raw="cs:0001",
                r28_raw="re:0000",
            )
            res_a = session.record_capture("actuate", actuated)
            self.assertFalse(res_a["zero_changes_detected"])
            self.assertFalse(res_a["complete"])

            restored = parse_live_frames_to_snapshot(
                hz_raw=f"hz:0100111,0000,0000,0000,{temp_hex},03A1,0000,0000",
                ic_raw="ic:0008",
                cs_raw="cs:0001",
                r28_raw="re:0000",
            )
            res_r = session.record_capture("restore", restored)
            if i < 2:
                self.assertFalse(res_r["complete"])
            else:
                self.assertTrue(res_r["complete"])

        # IC_0.b3 should rank #1 (higher frame priority than HZ_7.b8), and noisy HZ_4 must be excluded
        cands = session.candidates
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[0]["field"], "IC_0")
        self.assertEqual(cands[0]["bit"], 3)
        self.assertEqual(cands[0]["present_value"], 1)
        self.assertEqual(cands[0]["consistency"], 1.0)
        self.assertEqual(cands[1]["field"], "HZ_7")
        self.assertEqual(cands[1]["bit"], 8)
        self.assertEqual(cands[1]["present_value"], 0)

        # Live test evaluation (normal + inverted polarity)
        entry = build_sensor_map_entry(
            "drip_tray",
            "Drip Tray",
            cands[0],
            secondary_candidates=[cands[1]],
            verified_cycles=3,
        )
        snap_present = parse_live_frames_to_snapshot(ic_raw="ic:0008")
        snap_removed = parse_live_frames_to_snapshot(ic_raw="ic:0000")
        self.assertTrue(evaluate_sensor_rule(snap_present, entry)["is_present"])
        self.assertFalse(evaluate_sensor_rule(snap_removed, entry)["is_present"])
        self.assertFalse(evaluate_sensor_rule(snap_present, entry, invert_polarity=True)["is_present"])
        self.assertTrue(evaluate_sensor_rule(snap_removed, entry, invert_polarity=True)["is_present"])

    def test_analog_optical_hopper_correlation(self):
        session = GuidedProbeSession("bean_sensor_optical", target_cycles=3)
        idle = [
            parse_live_frames_to_snapshot(as_raw="as:0010,00A0"),  # delta 144
            parse_live_frames_to_snapshot(as_raw="as:0011,00A2"),  # delta 145
            parse_live_frames_to_snapshot(as_raw="as:0010,009F"),  # delta 143
        ]
        session.calibrate_noise(idle)

        for _ in range(3):
            # Empty hopper: delta drops to ~10
            session.record_capture("actuate", parse_live_frames_to_snapshot(as_raw="as:0010,001A"))
            # Full hopper: delta returns to ~144
            session.record_capture("restore", parse_live_frames_to_snapshot(as_raw="as:0010,00A0"))

        analog_cands = [c for c in session.candidates if c["kind"] == "analog_threshold"]
        self.assertTrue(analog_cands)
        top = analog_cands[0]
        self.assertEqual(top["field"], "AS_DELTA")
        self.assertEqual(top["direction"], "below")
        self.assertEqual(top["consistency"], 1.0)

        entry = build_sensor_map_entry("bean_sensor_optical", "Optical Bean Sensor", top)
        self.assertTrue(evaluate_sensor_rule(parse_live_frames_to_snapshot(as_raw="as:0010,00A0"), entry)["is_present"])
        self.assertFalse(evaluate_sensor_rule(parse_live_frames_to_snapshot(as_raw="as:0010,0018"), entry)["is_present"])

    def test_optional_eeprom_latch_backup_probe(self):
        mapper = _DummyMapper({
            "HZ:": "hz:0100111,0000",
            "IC:": "ic:0000",
            "CS:": "cs:0000",
            "AS:": "as:0010,0010",
            "RE:0028": "re:0000",
            "RE:0024": "re:0000",
        })
        snap_rest = extract_probe_signals(mapper, include_eeprom_latch=True, eeprom_addrs=[0x0024])
        self.assertIn("EE_0024", snap_rest["digital"])
        self.assertEqual(snap_rest["digital"]["EE_0024"]["source"], "eeprom_latch")

        session = GuidedProbeSession("service_door", target_cycles=3, include_eeprom_latch=True, eeprom_addrs=[0x0024])
        session.calibrate_noise([snap_rest, snap_rest])

        mapper.responses["RE:0024"] = "re:0004"  # bit 2 toggles
        snap_act = extract_probe_signals(mapper, include_eeprom_latch=True, eeprom_addrs=[0x0024])
        mapper.responses["RE:0024"] = "re:0000"
        snap_back = extract_probe_signals(mapper, include_eeprom_latch=True, eeprom_addrs=[0x0024])

        for _ in range(3):
            session.record_capture("actuate", snap_act)
            session.record_capture("restore", snap_back)

        self.assertEqual(len(session.candidates), 1)
        self.assertEqual(session.candidates[0]["source"], "eeprom_latch")
        self.assertEqual(session.candidates[0]["field"], "EE_0024")
        self.assertEqual(session.candidates[0]["bit"], 2)

    def test_not_tracked_and_custom_component(self):
        meta = get_component_meta("Chrome Flap #2", custom_label="Chrome Flap #2")
        self.assertEqual(meta["id"], "chrome_flap_2")
        self.assertEqual(meta["label"], "Chrome Flap #2")
        nt = build_not_tracked_entry("water_tank_lid")
        self.assertFalse(nt["tracked"])
        self.assertEqual(nt["label"], "Water Tank Lid")
        self.assertGreaterEqual(len(DEFAULT_PROBE_COMPONENTS), 8)

    def test_sensor_map_override_persistence(self):
        import os
        import tempfile
        from unittest import mock
        import profiles_db

        with tempfile.TemporaryDirectory() as tmpdir:
            ov_path = os.path.join(tmpdir, "sensor_overrides.json")
            with mock.patch.object(profiles_db, "SENSOR_OVERRIDES_FILE", ov_path):
                profiles_db.invalidate_model_specs_cache()
                entry = build_not_tracked_entry("water_tank_lid", notes="No lid switch on this model")
                profiles_db.save_sensor_map_override(
                    ef_code="EF999TEST",
                    component_id="water_tank_lid",
                    entry=entry,
                    model_name="Test Espresso",
                )
                eff = profiles_db.get_effective_sensor_map(ef_code="EF999TEST")
                self.assertIn("water_tank_lid", eff)
                self.assertFalse(eff["water_tank_lid"]["tracked"])
                profiles_db.invalidate_model_specs_cache()

    def test_optional_ai_copilot_functions(self):
        from unittest import mock
        import spectra_ai

        with mock.patch.object(spectra_ai, "_resolve_active_model", return_value=(True, "gemma3:1b", "")), \
             mock.patch.object(spectra_ai, "_maybe_auto_unload", return_value=None), \
             mock.patch.object(spectra_ai, "_query_llama_json") as mock_q:
            mock_q.return_value = (
                {
                    "recommended_order": ["drip_tray", "water_tank"],
                    "likely_not_tracked": ["water_tank_lid"],
                    "bench_hints": {"drip_tray": "Pull tray straight forward 5 cm."},
                    "summary": "Prioritize tray and tank switches first.",
                },
                None,
            )
            plan = spectra_ai.plan_guided_probe(
                machine_model="IMPRESSA XS9",
                ef_code="EF516M",
                available_components=DEFAULT_PROBE_COMPONENTS,
            )
            self.assertTrue(plan["success"])
            self.assertEqual(plan["recommended_order"][0], "drip_tray")
            self.assertIn("drip_tray", plan["hints"])

            mock_q.return_value = (
                {
                    "primary_index": 0,
                    "likely_inverted": False,
                    "coupling_warning": "Grounds drawer may share this reed switch.",
                    "confidence": "high",
                    "explanation": "IC_0.b3 is the raw reed input; HZ_7.b8 is the debounced state.",
                },
                None,
            )
            analysis = spectra_ai.analyze_probe_candidates(
                component_id="drip_tray",
                component_label="Drip Tray",
                candidates=[
                    {"kind": "digital_bit", "field": "IC_0", "bit": 3, "command": "IC:", "source": "live_io", "present_value": 1, "actuated_value": 0, "consistency": 1.0, "matched_cycles": 3, "total_cycles": 3},
                    {"kind": "digital_bit", "field": "HZ_7", "bit": 8, "command": "HZ:", "source": "live_io", "present_value": 0, "actuated_value": 1, "consistency": 1.0, "matched_cycles": 3, "total_cycles": 3},
                ],
                machine_model="IMPRESSA XS9",
                ef_code="EF516M",
            )
            self.assertTrue(analysis["success"])
            self.assertEqual(analysis["primary_index"], 0)
            self.assertEqual(analysis["confidence"], "high")

    def test_fast_poll_evaluates_verified_ic_sensor_map_and_clears_stale_alerts(self):
        from unittest import mock
        import profiles_db
        from spectra_stats.live_sensors import query_live_sensors

        class _StubConn:
            def __init__(self, ic_reply):
                self.is_open = True
                self.is_demo = False
                self.demo_vendor = "hardware"
                self.port_name = "/dev/ttyUSB0"
                self._cached_ef = "EF534M"
                self._cached_val_r29 = 0
                self._cached_val_r28 = 0
                self._as_supported = False
                self.ic_reply = ic_reply
                self.cmds = []

            def query_ascii(self, cmd):
                self.cmds.append(cmd)
                if cmd == "HZ:":
                    # Legacy HZ bits would falsely report tray missing / tank low
                    return "hz:0000,0000,0000,0000,0000,0000,0000,0000"
                if cmd == "IC:":
                    return self.ic_reply
                return ""

        smap = {
            "drip_tray": {
                "label": "Drip Tray",
                "tracked": True,
                "kind": "digital_bit",
                "command": "IC:",
                "field": "IC_0",
                "bit": 12,
                "present_value": 1,
            },
            "water_tank": {
                "label": "Water Tank",
                "tracked": True,
                "kind": "digital_bit",
                "command": "IC:",
                "field": "IC_0",
                "bit": 5,
                "present_value": 0,
            },
        }

        with mock.patch.object(profiles_db, "get_effective_sensor_map", return_value=smap):
            # Case 1: Tray inserted (b12=1 -> 0x1000) and Water Tank OK (b5=0)
            conn_ok = _StubConn("ic:1000")
            res_ok = query_live_sensors("/dev/ttyUSB0", conn=conn_ok, fast_poll=True)
            self.assertIn("IC:", conn_ok.cmds)
            sw_ok = {s["id"]: s for s in res_ok["switches"]}
            self.assertTrue(sw_ok["drip_tray"]["ok"])
            self.assertFalse(sw_ok["drip_tray"].get("door_open", False))
            self.assertTrue(sw_ok["water_tank"]["ok"])
            alert_names_ok = [a["name"] for a in res_ok["alerts"]]
            self.assertNotIn("Drip Tray Missing", alert_names_ok)
            self.assertNotIn("Water Tank Low / Empty", alert_names_ok)

            # Case 2: Tray removed (b12=0) and Water Tank empty (b5=1 -> 0x0020)
            conn_bad = _StubConn("ic:0020")
            res_bad = query_live_sensors("/dev/ttyUSB0", conn=conn_bad, fast_poll=True)
            sw_bad = {s["id"]: s for s in res_bad["switches"]}
            self.assertFalse(sw_bad["drip_tray"]["ok"])
            self.assertFalse(sw_bad["water_tank"]["ok"])
            alert_names_bad = [a["name"] for a in res_bad["alerts"]]
            self.assertIn("Drip Tray Missing", alert_names_bad)
            self.assertIn("Water Tank Low / Empty", alert_names_bad)

    def test_sensor_map_community_contribution_formatting(self):
        from unittest import mock
        import urllib.parse
        import github_auth
        import spectra_probe

        bundle = {
            "schema": "spectra.sensor_map.v1",
            "identity": {
                "manufacturer": "Jura",
                "ef_code": "EF534M",
                "article_number": "15145",
                "model_name": "WE6 Aroma G3",
            },
            "gateways": {"TY:": "ty:EF534M"},
            "sensor_map": {
                "drip_tray": {
                    "label": "Drip Tray",
                    "tracked": True,
                    "kind": "digital_bit",
                    "command": "IC:",
                    "field": "IC_0",
                    "bit": 12,
                    "present_value": 1,
                },
                "grounds_container": {
                    "label": "Coffee Grounds Container",
                    "tracked": False,
                    "notes": "Not tracked on WE6",
                },
            },
            "eeprom_words": {},
        }
        with mock.patch.object(github_auth, "resolve_token", return_value=None):
            ok, msg, url_out = spectra_probe.upload_capture_to_community_repo(
                bundle_data=bundle,
                open_browser=False,
            )
            self.assertFalse(ok)
            self.assertIn("Authentication missing", msg)
            self.assertIsNotNone(url_out)
            parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url_out).query)
            self.assertTrue(parsed["title"][0].startswith("[Sensor Map] WE6 Aroma G3"))
            self.assertIn("IC_0.b12", parsed["body"][0])
            self.assertIn("NOT TRACKED", parsed["body"][0])

    def test_override_preserves_richer_model_name_and_retries_re_read(self):
        from spectra_stats.session import JuraStatsSession

        class _FlakyConn:
            def __init__(self):
                self.is_open = True
                self._is_smart_connect = False
                self.re_e2_calls = 0

            def query_ascii(self, cmd, timeout=1.0):
                if cmd == "RE:00E2":
                    self.re_e2_calls += 1
                    # Simulate a transient timeout on first attempt, valid reply on retry
                    return "" if self.re_e2_calls == 1 else "re:0186"  # 0x0186 == 390
                return ""

        sess = JuraStatsSession("/dev/ttyUSB0")
        sess.conn = _FlakyConn()
        sess.is_legacy_cleartext = True
        sess.address_width = 4
        sess.model_family = "WE6 Aroma G3 RFID Smart Connect"
        sess.profile = {"model_family": "WE6 Aroma G3 RFID Smart Connect", "ef_code": "EF534M"}
        sess.last_eeprom = {0x0000: 12894, 0x00E0: 3820}

        ov = {
            "ef_code": "EF534M V01.03",
            "article_number": "15114",
            "model_name": "WE6",
            "products": [
                {"code": 2, "name": "Espresso", "addr": 0x0000, "is_double": False},
                {"code": 5, "name": "2 x Espresso", "addr": 0x00E0, "is_double": True},
                {"code": 7, "name": "2 x Coffee", "addr": 0x00E2, "is_double": True},
            ],
            "maintenance": [],
        }
        applied = sess.apply_local_offset_override(eeprom=dict(sess.last_eeprom), override_data=ov)
        self.assertTrue(applied)
        # Richer profile name must not be downgraded to short generic CSV name "WE6"
        self.assertEqual(sess.model_family, "WE6 Aroma G3 RFID Smart Connect")
        self.assertEqual(sess.profile["model_family"], "WE6 Aroma G3 RFID Smart Connect")
        # Retried RE:00E2 must recover 390 instead of dropping it to 0
        self.assertEqual(sess.conn.re_e2_calls, 2)
        self.assertEqual(sess.counters[7], 390)
        self.assertEqual(sess.total_preparations, 12894 + 3820 + 390)
        self.assertEqual(sess.total_cups, 12894 + (3820 + 390) * 2)


if __name__ == "__main__":
    unittest.main()
