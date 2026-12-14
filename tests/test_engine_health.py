"""#233/#193 regression: ASR probe follows HOST_ASR_BACKEND, not a fixed port."""
import json
import unittest
from unittest.mock import patch

from host import engine_health


class DummyResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AsrBackendTest(unittest.TestCase):
    def test_qwen3_probes_the_qwen_url_and_models_endpoint(self):
        env = {"HOST_ASR_BACKEND": "qwen3",
               "HOST_ASR_URL": "http://127.0.0.1:18800",
               "HOST_QWEN_ASR_URL": "http://127.0.0.1:8001"}
        with patch.dict("os.environ", env, clear=False):
            spec = engine_health.asr_backend()
        self.assertEqual(spec["backend"], "qwen3")
        self.assertEqual(spec["url"], "http://127.0.0.1:8001")
        self.assertEqual(spec["path"], "/v1/models")
        self.assertIn("qwen3", spec["label"])

    def test_kuntai_probes_sensevoice_healthz(self):
        env = {"HOST_ASR_BACKEND": "kuntai",
               "HOST_ASR_URL": "http://127.0.0.1:18800"}
        with patch.dict("os.environ", env, clear=False):
            spec = engine_health.asr_backend()
        self.assertEqual(spec["url"], "http://127.0.0.1:18800")
        self.assertEqual(spec["path"], "/healthz")
        self.assertIn("kuntai", spec["label"])

    def test_unset_backend_keeps_the_legacy_default(self):
        env = {"HOST_ASR_BACKEND": ""}
        with patch.dict("os.environ", env, clear=False):
            spec = engine_health.asr_backend()
        self.assertEqual(spec["url"], "http://127.0.0.1:18800")

    def test_probe_detail_names_the_effective_backend(self):
        spec = {"id": "asr", "label": "x", "url": "http://127.0.0.1:8001",
                "path": "/healthz", "eval": "healthz", "backend": "qwen3"}
        payload = {"ok": True, "model": "qwen3-asr", "device": "npu", "threads": 4}
        item = engine_health.probe_one(
            spec, opener=lambda url, timeout, context: DummyResponse(payload))
        self.assertTrue(item["ok"])
        self.assertIn("生效后端 qwen3", item["detail"])
        self.assertIn("qwen3-asr", item["detail"])


class ProbeEnginesTest(unittest.TestCase):
    def test_qwen3_model_list_and_llm_are_reported(self):
        env = {"HOST_ASR_BACKEND": "qwen3",
               "HOST_QWEN_ASR_URL": "http://asr:8001",
               "MAGPIE_BASE_URL": "http://llm:18010/v1",
               "TTS_SERVER": "",
               "RENDER_URL": ""}
        responses = {
            "http://asr:8001/v1/models": {"data": [{"id": "qwen3-asr"}]},
            "http://llm:18010/v1/models": {"data": [{"id": "qwen4-35b"}]},
        }

        def opener(url, timeout, context):
            return DummyResponse(responses[url])

        with patch.dict("os.environ", env, clear=False):
            data = engine_health.probe_engines(opener=opener)
        self.assertTrue(data["ok"], data)
        asr = next(c for c in data["checks"] if c["id"] == "asr")
        self.assertEqual(asr["backend"], "qwen3")
        self.assertEqual(asr["detail"], "qwen3-asr（生效后端 qwen3）")

    def test_unreachable_effective_backend_is_an_error(self):
        env = {"HOST_ASR_BACKEND": "qwen3",
               "HOST_QWEN_ASR_URL": "http://asr:8001",
               "MAGPIE_BASE_URL": "http://llm:18010/v1"}

        def opener(_url, timeout, context):
            raise ConnectionRefusedError("refused")

        with patch.dict("os.environ", env, clear=False):
            data = engine_health.probe_engines(opener=opener)
        self.assertEqual(data["errors"], ["asr", "llm"])
        self.assertFalse(data["ok"])


if __name__ == "__main__":
    unittest.main()
