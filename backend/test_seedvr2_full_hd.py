"""Tests for SeedVR2 full-HD configuration, model registry, presets, validation, and chained AI refinement."""
import tempfile
import unittest
from pathlib import Path

from .workflows import (
    SEEDVR2_MODELS,
    SEEDVR2_PRESETS,
    WorkflowError,
    WorkflowStore,
    adapt_seedvr2,
)


class SeedVR2FullHDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowStore(Path(self.tmp.name))

    def test_official_model_registry_contains_verified_filenames(self):
        by_name = {m["filename"]: m for m in SEEDVR2_MODELS}
        for fname in (
            "seedvr2_ema_7b_sharp_fp16.safetensors",
            "seedvr2_ema_7b_sharp_fp8_e4m3fn_mixed_block35_fp16.safetensors",
            "seedvr2_ema_7b_fp16.safetensors",
            "seedvr2_ema_7b_fp8_e4m3fn_mixed_block35_fp16.safetensors",
            "seedvr2_ema_3b_fp16.safetensors",
            "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
            "ema_vae_fp16.safetensors",
        ):
            self.assertIn(fname, by_name)
            self.assertTrue(by_name[fname]["url"].startswith("https://huggingface.co/"))
            self.assertIn(by_name[fname]["repo"], ("numz/SeedVR2_comfyUI", "AInVFX/SeedVR2_comfyUI"))

    def test_single_image_seedvr2_preserves_legacy_defaults_when_omitted(self):
        built = self.store.build({"mode": "seedvr2", "image": "girl.png"})
        prompt = built["prompt"]
        dit = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        vae = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadVAEModel")["inputs"]
        up = next(n for n in prompt.values() if n["class_type"] == "SeedVR2VideoUpscaler")["inputs"]

        self.assertEqual(dit["model"], "seedvr2_ema_3b_fp8_e4m3fn.safetensors")
        self.assertEqual(dit["blocks_to_swap"], 32)
        self.assertFalse(dit["swap_io_components"])
        self.assertEqual(dit["offload_device"], "cpu")
        self.assertEqual(dit["attention_mode"], "sdpa")

        self.assertEqual(vae["model"], "ema_vae_fp16.safetensors")
        self.assertTrue(vae["encode_tiled"])
        self.assertEqual(vae["encode_tile_size"], 1024)
        self.assertEqual(vae["encode_tile_overlap"], 128)
        self.assertTrue(vae["decode_tiled"])
        self.assertEqual(vae["decode_tile_size"], 768)
        self.assertEqual(vae["decode_tile_overlap"], 128)
        self.assertEqual(vae["offload_device"], "cpu")

        self.assertEqual(up["resolution"], 2048)
        self.assertEqual(up["max_resolution"], 0)
        self.assertEqual(up["color_correction"], "lab")
        self.assertEqual(up["input_noise_scale"], 0.0)
        self.assertEqual(up["latent_noise_scale"], 0.0)
        self.assertEqual(up["offload_device"], "cpu")
        self.assertEqual(up["batch_size"], 1)

    def test_single_image_seedvr2_full_hd_preset_injection(self):
        preset = SEEDVR2_PRESETS["full_hd"]["image"]
        built = self.store.build({
            "mode": "seedvr2",
            "workflow_id": "seedvr2",
            "image": "cg.png",
            "seedvr2": preset,
        })
        prompt = built["prompt"]
        dit = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        vae = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadVAEModel")["inputs"]
        up = next(n for n in prompt.values() if n["class_type"] == "SeedVR2VideoUpscaler")["inputs"]

        self.assertEqual(dit["model"], "seedvr2_ema_7b_sharp_fp16.safetensors")
        self.assertEqual(dit["blocks_to_swap"], 0)
        self.assertFalse(dit["swap_io_components"])
        self.assertEqual(dit["offload_device"], "none")
        self.assertEqual(dit["attention_mode"], "sdpa")

        self.assertFalse(vae["encode_tiled"])
        self.assertFalse(vae["decode_tiled"])
        self.assertEqual(vae["encode_tile_size"], 1536)
        self.assertEqual(vae["encode_tile_overlap"], 256)
        self.assertEqual(vae["decode_tile_size"], 1536)
        self.assertEqual(vae["decode_tile_overlap"], 256)
        self.assertEqual(vae["offload_device"], "none")

        self.assertEqual(up["resolution"], 2560)
        self.assertEqual(up["max_resolution"], 4096)
        self.assertEqual(up["color_correction"], "wavelet")
        self.assertAlmostEqual(up["input_noise_scale"], 0.08)
        self.assertAlmostEqual(up["latent_noise_scale"], 0.0)
        self.assertEqual(up["offload_device"], "none")
        self.assertTrue(built["params"]["free_gpu_before_run"])

    def test_video_seedvr2_full_hd_and_batch_size_alias(self):
        built = self.store.build({
            "mode": "video_seedvr2",
            "workflow_id": "video-seedvr2",
            "source_video": "clip.mp4",
            "seedvr2": {
                "dit_model": "seedvr2_ema_7b_sharp_fp16.safetensors",
                "resolution": 1440,
                "max_resolution": 4096,
                "color_correction": "wavelet",
                "input_noise_scale": 0.08,
                "latent_noise_scale": 0.02,
                "blocks_to_swap": 0,
                "swap_io_components": False,
                "offload_device": "none",
                "encode_tiled": True,
                "encode_tile_size": 1536,
                "decode_tiled": True,
                "decode_tile_size": 1536,
                "tile_overlap": 256,
                "attention_mode": "flash_attn_2",
                "batch_size": 21,
                "temporal_overlap": 3,
                "prepend_frames": 2,
                "uniform_batch_size": False,
                "video_crf": 12,
            },
        })
        prompt = built["prompt"]
        dit = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        vae = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadVAEModel")["inputs"]
        up = next(n for n in prompt.values() if n["class_type"] == "SeedVR2VideoUpscaler")["inputs"]

        self.assertEqual(dit["model"], "seedvr2_ema_7b_sharp_fp16.safetensors")
        self.assertEqual(dit["offload_device"], "none")
        self.assertEqual(dit["attention_mode"], "flash_attn_2")
        self.assertEqual(vae["encode_tile_size"], 1536)
        self.assertEqual(vae["encode_tile_overlap"], 256)
        self.assertEqual(vae["decode_tile_size"], 1536)
        self.assertEqual(vae["decode_tile_overlap"], 256)
        self.assertEqual(up["resolution"], 1440)
        self.assertEqual(up["max_resolution"], 4096)
        self.assertEqual(up["batch_size"], 21)
        self.assertEqual(up["temporal_overlap"], 3)
        self.assertEqual(up["prepend_frames"], 2)
        self.assertFalse(up["uniform_batch_size"])
        self.assertAlmostEqual(up["input_noise_scale"], 0.08)
        self.assertAlmostEqual(up["latent_noise_scale"], 0.02)
        self.assertEqual(built["params"]["frame_batch_size"], 21)
        self.assertEqual(built["params"]["batch_size"], 1)
        self.assertEqual(built["params"]["video_crf"], 12)

    def test_chained_ai_refinement_forwards_full_seedvr2_settings(self):
        built = self.store.build({
            "mode": "txt2img",
            "model": "wai_illustrious_sdxl_v17.safetensors",
            "prompt": "1girl, detailed hair",
            "upscale": {
                "enabled": True,
                "mode": "ai",
                "workflow": "seedvr2",
                "seedvr2": SEEDVR2_PRESETS["full_hd"]["image"],
            },
        })
        prompt = built["prompt"]
        dit = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        vae = next(n for n in prompt.values() if n["class_type"] == "SeedVR2LoadVAEModel")["inputs"]
        up = next(n for n in prompt.values() if n["class_type"] == "SeedVR2VideoUpscaler")["inputs"]

        self.assertEqual(dit["model"], "seedvr2_ema_7b_sharp_fp16.safetensors")
        self.assertEqual(dit["blocks_to_swap"], 0)
        self.assertEqual(dit["offload_device"], "none")
        self.assertFalse(vae["encode_tiled"])
        self.assertFalse(vae["decode_tiled"])
        self.assertEqual(up["resolution"], 2560)
        self.assertEqual(up["max_resolution"], 4096)
        self.assertEqual(up["color_correction"], "wavelet")
        self.assertAlmostEqual(up["input_noise_scale"], 0.08)
        self.assertTrue(built["params"]["free_gpu_before_run"])
        req_names = {m["comfy_name"] for m in built["required_models"]}
        self.assertIn("seedvr2_ema_7b_sharp_fp16.safetensors", req_names)
        self.assertIn("ema_vae_fp16.safetensors", req_names)

    def test_safety_guards_and_validation(self):
        # BlockSwap > 0 with offload_device='none' automatically promotes offload_device to 'cpu'
        guarded = self.store.build({
            "mode": "seedvr2",
            "image": "a.png",
            "seedvr2": {
                "blocks_to_swap": 16,
                "offload_device": "none",
            },
        })
        dit = next(n for n in guarded["prompt"].values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        self.assertEqual(dit["offload_device"], "cpu")
        self.assertEqual(guarded["params"]["offload_device"], "cpu")

        # Invalid parameters are cleanly rejected
        for bad in (
            {"mode": "seedvr2", "image": "a.png", "resolution": 1081},
            {"mode": "seedvr2", "image": "a.png", "color_correction": "bogus"},
            {"mode": "seedvr2", "image": "a.png", "attention_mode": "invalid_attn"},
            {"mode": "seedvr2", "image": "a.png", "input_noise_scale": 1.5},
            {"mode": "seedvr2", "image": "a.png", "latent_noise_scale": -0.1},
            {"mode": "seedvr2", "image": "a.png", "blocks_to_swap": 40},
            {"mode": "seedvr2", "image": "a.png", "offload_device": "tpu"},
            {"mode": "seedvr2", "image": "a.png", "encode_tiled": True, "encode_tile_size": 512, "encode_tile_overlap": 512},
            {"mode": "seedvr2", "image": "a.png", "decode_tile_size": 500},  # not multiple of 32
            {"mode": "video_seedvr2", "source_video": "v.mp4", "seedvr2": {"batch_size": 8}},  # not 4n+1
            {"mode": "video_seedvr2", "source_video": "v.mp4", "frame_batch_size": 5, "temporal_overlap": 5},
        ):
            with self.subTest(bad=bad), self.assertRaises(WorkflowError):
                self.store.build(bad)

    def test_adapt_seedvr2_keeps_compatibility_with_minimal_schema(self):
        built = self.store.build({
            "mode": "seedvr2",
            "image": "cg.png",
            "seedvr2": SEEDVR2_PRESETS["full_hd"]["image"],
        })
        minimal_info = {
            "SeedVR2LoadDiTModel": {"input": {"required": {"model": [["seedvr2_ema_7b_sharp_fp16.safetensors"]], "device": [["cuda:0"]]}}},
            "SeedVR2LoadVAEModel": {"input": {"required": {"model": [["ema_vae_fp16.safetensors"]], "device": [["cuda:0"]]}}},
        }
        adapted = adapt_seedvr2(built["prompt"], minimal_info)
        dit = next(n for n in adapted.values() if n["class_type"] == "SeedVR2LoadDiTModel")["inputs"]
        self.assertEqual(set(dit.keys()), {"model", "device"})


if __name__ == "__main__":
    unittest.main()
