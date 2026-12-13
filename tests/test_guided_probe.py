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


if __name__ == "__main__":
    unittest.main()
