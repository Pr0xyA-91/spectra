"""Regression tests for Wave 4 structural modularization:
- drivers/ble_base.py shared asyncio loop/close base + Jura/Nivona inheritance
- drivers/nivona/{serial_catalog,serial_protocol,driver}.py split & re-exports
- spectra_hmi/{llama_hw_probe,llama_downloader,llama_service}.py split & re-exports
- machine_library.py / profiles_db.py shallow-copy cache mutation isolation
"""

import unittest


class TestWave4Modularization(unittest.TestCase):
    def test_ble_base_inherited_by_jura_and_nivona(self):
        from drivers.ble_base import BleAsyncLoopMixin
        from drivers.jura.ble_transport import JuraBleConnection
        from drivers.nivona.ble_transport import NivonaBleConnection

        self.assertTrue(issubclass(JuraBleConnection, BleAsyncLoopMixin))
        self.assertTrue(issubclass(NivonaBleConnection, BleAsyncLoopMixin))

    def test_nivona_driver_split_reexports(self):
        from drivers.nivona import driver as drv_mod
        from drivers.nivona import serial_catalog as cat_mod
        from drivers.nivona import serial_protocol as proto_mod

        self.assertTrue(issubclass(drv_mod.NivonaDriver, proto_mod.NivonaSerialProtocolMixin))
        self.assertIs(drv_mod.parse_nivona_error_log_struct, cat_mod.parse_nivona_error_log_struct)
        self.assertIs(drv_mod.build_nivona_telegram, proto_mod.build_nivona_telegram)
        self.assertIs(drv_mod.verify_nivona_checksum, proto_mod.verify_nivona_checksum)

    def test_llama_service_split_reexports(self):
        from spectra_hmi import llama_downloader as dl_mod
        from spectra_hmi import llama_hw_probe as hw_mod
        from spectra_hmi import llama_service as svc_mod

        self.assertTrue(issubclass(svc_mod.HmiLlamaMixin, hw_mod.HmiLlamaHwProbeMixin))
        self.assertTrue(issubclass(svc_mod.HmiLlamaMixin, dl_mod.HmiLlamaDownloaderMixin))
        self.assertIs(svc_mod.verify_ai_manifest_signature, dl_mod.verify_ai_manifest_signature)

    def test_machine_library_shallow_copy_isolates_cache(self):
        import machine_library

        res1 = machine_library.list_machines()
        m1 = res1["machines"] if isinstance(res1, dict) else res1
        self.assertTrue(isinstance(m1, list) and len(m1) > 0)
        orig_model = m1[0].get("model")
        m1[0]["model"] = "MUTATED_TEST_SENTINEL"
        res2 = machine_library.list_machines()
        m2 = res2["machines"] if isinstance(res2, dict) else res2
        self.assertEqual(m2[0].get("model"), orig_model)


if __name__ == "__main__":
    unittest.main()
