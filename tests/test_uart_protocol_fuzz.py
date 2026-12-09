#!/usr/bin/env python3
"""
Deterministic seeded fuzz & property tests for Jura ASCII & Smart Connect protocol validation.
Ensures sleeping-machine UART echoes, truncated frames, and binary noise never latch
wire_mode / _is_smart_connect or produce false Smart Connect handshakes.
"""

import random
import unittest

import jura_protocol as jp
import serial_io


class TestUartProtocolFuzz(unittest.TestCase):
    def test_is_valid_ascii_reply_rejects_sleep_echoes_and_noise(self):
        # Real sleeping-machine UART echoes observed on Jura E6
        bad_replies = [
            "Td¥SC\nY:",
            "Y:",
            "TY:",
            "\x00ty:EF532M",
            "ty:EF532M\x07",
            "random:garbage",
            "hz:01010010",  # mismatched prefix for TY:
            "",
            None,
        ]
        for bad in bad_replies:
            with self.subTest(bad=bad):
                self.assertFalse(jp.is_valid_ascii_reply("TY:", bad))

        # Genuine Jura ASCII replies
        good_pairs = [
            ("TY:", "ty:EF532M V01.31"),
            ("TY$:", "ty$:EF532D V01.30"),
            ("TY$:", "ty:EF532D V01.30"),
            ("RT:0000", "rt:1B9C0000823B0000"),
            ("RE:007E", "re:3A00"),
            ("HZ:", "hz:01010010001000,0282"),
            ("IC:", "ic:1708"),
            ("TY:", "err:"),
            ("TY:", "ok:"),
        ]
        for cmd, resp in good_pairs:
            with self.subTest(cmd=cmd, resp=resp):
                self.assertTrue(jp.is_valid_ascii_reply(cmd, resp))

    def test_strict_encrypted_frame_decoder_rejects_random_noise_fuzz(self):
        rng = random.Random(20261208)
        accepted_garbage = 0
        for _ in range(500):
            length = rng.randint(1, 32)
            raw_body = bytes(rng.randrange(0, 256) for _ in range(length))
            frame = b"&" + raw_body + b"\r\n"
            pt = jp.decode_encrypted_frame(frame, strict_ascii=True)
            if pt is not None:
                # If by 1-in-a-million chance random bytes decode to printable ASCII starting with '@',
                # verify it has zero non-printable chars and zero replacement chars.
                self.assertNotIn("\ufffd", pt)
                self.assertTrue(pt.strip().startswith("@"))
                accepted_garbage += 1
        # Statistically should be 0 out of 500
        self.assertLessEqual(accepted_garbage, 1)

    def test_smart_connect_reply_validation_and_roundtrip_property(self):
        rng = random.Random(15058)
        # Valid @T0..@t3 replies
        self.assertTrue(jp.is_valid_smart_connect_reply("@T0", "@t0"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@T0", "@t0:0100"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@T1", "@T2:01C000"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@t2:818000", "@T3:EF536M V02.01"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@TF:", "@tf:00000000"))

        # Echoes and garbage must be rejected
        self.assertFalse(jp.is_valid_smart_connect_reply("@T0", "@T0"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@T0", "z\x10sQ"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@T0", "@T2:WRONG"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@T1", "@T1"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@t2:818000", "@t2:818000"))

        # Roundtrip property across random keys & carriers
        sample_cmds = [
            ("@T0", "@t0\r\n"),
            ("@T1", "@T2:01C000\r\n"),
            ("@t2:818000", "@T3:EF536M V02.01\r\n"),
            ("@TR:32,00", "@tr:32,00,0001000200030004\r\n"),
        ]
        for _ in range(100):
            cmd, reply = rng.choice(sample_cmds)
            key = rng.randrange(0, 256)
            carrier = rng.choice(jp.WIRE_CARRIER_PROBE_ORDER)
            wire_echo = jp.encode_wire(jp.build_encrypted_frame(cmd + "\r\n", key), carrier)
            wire_reply = jp.encode_wire(jp.build_encrypted_frame(reply, (key + 1) & 0xFF), carrier)
            decoded, _ = jp.decode_wire(wire_echo + wire_reply)
            scanned = serial_io.JuraSerialConnection._scan_decrypted_frames(decoded, cmd)
            self.assertEqual(scanned, reply)


if __name__ == "__main__":
    unittest.main()
