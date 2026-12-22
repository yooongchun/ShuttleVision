import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.setup import model_store
from shuttle import runtime_paths as paths


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self, amount=None):
        if amount is None or amount < 0:
            return self.payload
        if not hasattr(self, "pos"):
            self.pos = 0
        data = self.payload[self.pos : self.pos + amount]
        self.pos += len(data)
        return data

    def __iter__(self):
        return iter(self.payload)



class FakeBucket:
    def __init__(self, objects=None, fail=()):
        self.objects = dict(objects or {})
        self.fail = set(fail)
        self.uploaded = []
        self.downloaded = []

    def get_object(self, key):
        self.downloaded.append(key)
        if key in self.fail or key not in self.objects:
            raise RuntimeError("NoSuchKey: " + key)
        return FakeResponse(self.objects[key])

    def put_object(self, key, payload, headers=None):
        self.objects[key] = bytes(payload)
        self.uploaded.append(key)

    def put_object_from_file(self, key, filename):
        self.objects[key] = Path(filename).read_bytes()
        self.uploaded.append(key)


class ModelStoreTests(unittest.TestCase):
    def test_incomplete_config_is_rejected_and_absent_is_optional(self):
        with patch.object(paths, "LOCAL", {}), patch.dict(
            __import__("os").environ,
            {
                "SHUTTLE_OSS_ENDPOINT": "",
                "ALIBABA_CLOUD_OSS_ENDPOINT": "",
                "SHUTTLE_OSS_BUCKET": "",
                "ALIBABA_CLOUD_OSS_BUCKET": "",
                "SHUTTLE_OSS_ACCESS_KEY_ID": "",
                "ALIBABA_CLOUD_ACCESS_KEY_ID": "",
                "SHUTTLE_OSS_ACCESS_KEY_SECRET": "",
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "",
                "SHUTTLE_OSS_SECURITY_TOKEN": "",
                "ALIBABA_CLOUD_SECURITY_TOKEN": "",
                "SHUTTLE_OSS_PREFIX": "",
            },
        ):
            self.assertIsNone(model_store.load_config())
            self.assertFalse(model_store.download_models())
        with patch.object(
            paths,
            "LOCAL",
            {"oss": {"endpoint": "oss-cn-hangzhou.aliyuncs.com", "bucket": "my-bucket"}},
        ):
            with self.assertRaises(ValueError):
                model_store.load_config()

    def test_upload_manifest_and_download_restores_verified_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_dir = root / "models"
            (model_dir / "huji/singles").mkdir(parents=True)
            files = {
                "tracknet3_cpu.onnx": b"tracknet-test-payload",
                "yolov8n-pose/model.onnx": b"pose-test-payload",
                "huji/singles/model.ncnn.param": b"param",
                "huji/singles/model.ncnn.bin": b"bin",
                "huji/singles/metadata.yaml": b"metadata",
                "inpaintnet_cpu.onnx": b"inpaint",
                "inpaintnet.sha256": b"a963a3085479567c0c4f39448e463914117e1af95748152b28a48621a09229e4\n",
            }
            (model_dir / "inpaintnet_cpu.onnx").write_bytes(files["inpaintnet_cpu.onnx"])
            (model_dir / "yolov8n-pose").mkdir()
            for rel, payload in files.items():
                (model_dir / rel).write_bytes(payload)
            config = {
                "endpoint": "https://oss-cn-test.aliyuncs.com",
                "bucket": "test-bucket",
                "access_key_id": "id",
                "access_key_secret": "secret",
                "security_token": "",
                "prefix": "shuttlevision/models",
            }
            bucket = FakeBucket()
            with (
                patch.object(model_store.paths, "MODELS", model_dir),
                patch.object(paths, "LOCAL", {}),
                patch.object(model_store, "load_config", return_value=config),
                patch.object(model_store, "_bucket", return_value=bucket),
            ):
                self.assertTrue(model_store.upload_models())
                self.assertIn("shuttlevision/models/model-manifest.json", bucket.objects)
                manifest = json.loads(
                    bucket.objects["shuttlevision/models/model-manifest.json"]
                )
                self.assertEqual(manifest["schema"], model_store.MANIFEST_SCHEMA)
                self.assertEqual(
                    {entry["path"] for entry in manifest["models"]}, set(files)
                )
                self.assertTrue(
                    all(
                        entry["path"] in model_store.ARTIFACTS
                        for entry in manifest["models"]
                    )
                )
                # Remove local copies; the download must restore exactly the uploaded bytes.
                for rel in files:
                    (model_dir / rel).unlink()
                bucket.downloaded.clear()
                self.assertTrue(model_store.download_models())
                for rel, payload in files.items():
                    self.assertEqual((model_dir / rel).read_bytes(), payload)
                self.assertIn("shuttlevision/models/model-manifest.json", bucket.downloaded)

    def test_checksum_mismatch_removes_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_dir = Path(tmp) / "models"
            model_dir.mkdir()
            good = b"right payload"
            manifest = {
                "schema": model_store.MANIFEST_SCHEMA,
                "models": [
                    {
                        "path": "tracknet3_cpu.onnx",
                        "size": len(good),
                        "sha256": "0" * 64,
                    }
                ],
            }
            config = {
                "endpoint": "oss-test",
                "bucket": "bucket",
                "access_key_id": "id",
                "access_key_secret": "secret",
                "prefix": "p",
            }
            bucket = FakeBucket(
                {"p/model-manifest.json": json.dumps(manifest).encode(), "p/tracknet3_cpu.onnx": good}
            )
            with (
                patch.object(model_store.paths, "MODELS", model_dir),
                patch.object(paths, "LOCAL", {}),
                patch.object(model_store, "load_config", return_value=config),
                patch.object(model_store, "_bucket", return_value=bucket),
            ):
                with self.assertRaisesRegex(ValueError, "校验失败"):
                    model_store.download_models()
                self.assertFalse((model_dir / "tracknet3_cpu.onnx").exists())
                self.assertFalse((model_dir / "tracknet3_cpu.onnx.part").exists())

    def test_manifest_rejects_untrusted_paths_and_wrong_schema(self):
        with self.assertRaises(ValueError):
            model_store._validate_manifest(
                {"schema": model_store.MANIFEST_SCHEMA, "models": [{"path": "../secret", "size": 1, "sha256": "a" * 64}]}
            )
        with self.assertRaises(ValueError):
            model_store._validate_manifest({"schema": 0, "models": []})

    def test_fetch_all_uses_oss_and_falls_back_to_upstream(self):
        from shuttle.setup import fetch_models

        calls = []
        with (
            patch.object(model_store, "download_models", return_value=True),
            patch.object(fetch_models, "ensure_tracknet", side_effect=lambda r: calls.append("tracknet")),
            patch.object(fetch_models, "ensure_yolo", side_effect=lambda r: calls.append("yolo")),
            patch.object(fetch_models, "ensure_huji", side_effect=lambda r: calls.append("huji")),
            patch.object(fetch_models, "ensure_inpaintnet", side_effect=lambda r: calls.append("inpaint")),
        ):
            fetch_models.fetch_all(lambda _: None)
        self.assertEqual(calls, ["tracknet", "yolo", "huji", "inpaint"])
        calls.clear()
        with (
            patch.object(model_store, "download_models", side_effect=RuntimeError("offline")),
            patch.object(fetch_models, "ensure_tracknet", side_effect=lambda r: calls.append("tracknet")),
            patch.object(fetch_models, "ensure_yolo", side_effect=lambda r: calls.append("yolo")),
            patch.object(fetch_models, "ensure_huji", side_effect=lambda r: calls.append("huji")),
            patch.object(fetch_models, "ensure_inpaintnet", side_effect=lambda r: calls.append("inpaint")),
        ):
            fetch_models.fetch_all(lambda _: None)
        self.assertEqual(calls, ["tracknet", "yolo", "huji", "inpaint"])


if __name__ == "__main__":
    unittest.main()
