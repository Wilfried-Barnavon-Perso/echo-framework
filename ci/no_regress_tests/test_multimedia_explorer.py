# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration (mockés) pour la plage temporelle, le FPS adaptatif et get_file_metadata."""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, List, Optional, Tuple
from unittest import mock

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_core  # noqa: E402
from echo_constants import (  # noqa: E402
    ECHO_THINKING_TOOL_SPECIALIST,
    ECHO_VIDEO_DEFAULT_FPS,
    ECHO_VIDEO_MAX_FPS,
    ECHO_VIDEO_MIN_FPS,
    ECHO_VIDEO_SKIP_NOREF_MAX_FPS,
)
from engines._gemini_shared.codec import normalize_contents_for_gemini  # noqa: E402
from echo_prompts import (  # noqa: E402
    SYS_EXPLORE_SENSORY,
    SYS_EXPLORE_SENSORY_AUDIO,
    SYS_EXPLORE_SENSORY_DOCUMENT,
    SYS_EXPLORE_SENSORY_IMAGE,
)
from echo_tool_guides import EchoToolGuidesManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()
explorer_mod: Any = None


from echo_constants import get_gemini_mime  # noqa: E402


def _load_explorer_module():
    mod_name = "echo_test_file_content_explorer"
    spec = importlib.util.spec_from_file_location(mod_name, str(TOOLS_DIR / "file_content_explorer.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def setUpModule() -> None:
    global explorer_mod
    _ISOLATION_GUARD.snapshot()
    explorer_mod = _load_explorer_module()


def tearDownModule() -> None:
    global explorer_mod
    explorer_mod = None
    _ISOLATION_GUARD.restore()


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _build_synthetic_fmp4(fragment_frame_counts: List[int], mdat_payload_size: int = 32) -> bytearray:
    """Construit un buffer fMP4 synthétique valide (moov + fragments moof/mdat)."""
    buf = bytearray()
    buf.extend(_box(b"moov", b"\x00" * 8))
    for frame_count in fragment_frame_counts:
        tfhd_payload = struct.pack(">II", 0, 1)  # version/flags + track_id=1
        trun_payload = struct.pack(">II", 0, frame_count)  # version/flags + sample_count
        traf = _box(b"traf", _box(b"tfhd", tfhd_payload) + _box(b"trun", trun_payload))
        moof = _box(b"moof", traf)
        mdat = _box(b"mdat", b"\xaa" * mdat_payload_size)
        buf.extend(moof)
        buf.extend(mdat)
    return buf


class _FakeStdout:
    def __init__(self, data: bytes, chunk_size: int = 65536) -> None:
        self._data = data
        self._pos = 0
        self._chunk_size = chunk_size

    async def read(self, n: int = 65536) -> bytes:
        if self._pos >= len(self._data):
            return b""
        step = min(n, self._chunk_size)
        chunk = self._data[self._pos:self._pos + step]
        self._pos += len(chunk)
        return chunk


class _FakeProc:
    def __init__(
        self,
        stdout_data: bytes = b"",
        stderr_data: bytes = b"",
        returncode: int = 0,
    ) -> None:
        self.stdout = _FakeStdout(stdout_data)
        self._stdout_data = stdout_data
        self._stderr_data = stderr_data
        self.returncode = returncode
        self.killed = False

    async def communicate(self) -> Tuple[bytes, bytes]:
        return self._stdout_data, self._stderr_data

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode


class TestTimecodeAndFpsHelpers(unittest.TestCase):
    """Tests des parseurs temporels, fractions FPS et recalage des timestamps."""

    def setUp(self) -> None:
        self.tools = explorer_mod.Tools()

    def test_parse_timecode_valid_inputs(self) -> None:
        self.assertIsNone(self.tools._parse_timecode_to_seconds(None))
        self.assertIsNone(self.tools._parse_timecode_to_seconds(""))
        self.assertIsNone(self.tools._parse_timecode_to_seconds("   "))
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds("01:30"), 90.0)
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds("00:01:30.250"), 90.25)
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds("90"), 90.0)
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds("12.5s"), 12.5)
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds(45), 45.0)
        self.assertAlmostEqual(self.tools._parse_timecode_to_seconds(0), 0.0)

    def test_parse_timecode_invalid_inputs(self) -> None:
        for bad in ("-5", "01:75", "00:01:60", "abc", True, False, float("nan"), float("inf"), "1:02:03:04", -1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.tools._parse_timecode_to_seconds(bad)

    def test_parse_fps_fraction(self) -> None:
        ntsc = self.tools._parse_fps_fraction("30000/1001")
        self.assertIsNotNone(ntsc)
        self.assertAlmostEqual(ntsc, 30000.0 / 1001.0, places=5)
        self.assertAlmostEqual(self.tools._parse_fps_fraction("25"), 25.0)
        self.assertIsNone(self.tools._parse_fps_fraction("0/0"))
        self.assertIsNone(self.tools._parse_fps_fraction("-1"))
        self.assertIsNone(self.tools._parse_fps_fraction("25/0"))
        self.assertIsNone(self.tools._parse_fps_fraction(""))
        self.assertIsNone(self.tools._parse_fps_fraction("1500"))

    def test_shift_timestamps_integer_and_ms(self) -> None:
        self.assertEqual(
            self.tools._shift_timestamps("Début [00:05] puis [00:01:02 - 00:01:10].", 300.0),
            "Début [00:05:05] puis [00:06:02 - 00:06:10].",
        )
        self.assertEqual(
            self.tools._shift_timestamps("Action [00:01.250 - 00:02.500]", 10.0),
            "Action [00:00:11.250 - 00:00:12.500]",
        )
        self.assertEqual(
            self.tools._shift_timestamps("Action [00:01.250 - 00:02.500]", 0.5),
            "Action [00:00:01.750 - 00:00:03]",
        )
        self.assertEqual(
            self.tools._shift_timestamps("Repère [00:05]", 1.25),
            "Repère [00:00:06.250]",
        )

    def test_trim_fmp4_to_max_bytes_scales_with_target_fps(self) -> None:
        # 2 fragments de 10 frames chacun (= 20 frames au total) + 1 fragment au-delà de max_bytes
        frag_2 = _build_synthetic_fmp4([10, 10], mdat_payload_size=24)
        max_bytes = len(frag_2)
        buf = bytearray(frag_2)
        extra = _build_synthetic_fmp4([10], mdat_payload_size=24)[16:]  # moof+mdat sans second moov
        buf.extend(extra)

        for target_fps in (1.0, 5.0, 10.0):
            trimmed, dur = self.tools._trim_fmp4_to_max_bytes(buf, max_bytes, target_fps=target_fps)
            self.assertIsNotNone(trimmed)
            self.assertEqual(len(trimmed), max_bytes)
            self.assertAlmostEqual(dur, 20.0 / target_fps, places=6)


class TestMediaProbingAndFfmpegArgs(unittest.IsolatedAsyncioTestCase):
    """Tests async de _probe_media_info et des flags FFmpeg générés par _extract_media_segment_bytes."""

    def setUp(self) -> None:
        self.tools = explorer_mod.Tools()

    async def test_probe_media_info_ffprobe_json(self) -> None:
        payload = json.dumps({
            "format": {"duration": "123.45"},
            "streams": [
                {"codec_type": "audio", "avg_frame_rate": "0/0"},
                {"codec_type": "video", "avg_frame_rate": "30000/1001", "r_frame_rate": "30/1"},
            ],
        }).encode("utf-8")
        proc = _FakeProc(stdout_data=payload)

        with mock.patch("shutil.which", return_value="/usr/bin/ffprobe"):
            with mock.patch("asyncio.create_subprocess_exec", return_value=proc) as exec_mock:
                dur, fps = await self.tools._probe_media_info("/tmp/sample.mp4")

        self.assertAlmostEqual(dur, 123.45, places=3)
        self.assertAlmostEqual(fps, 30000.0 / 1001.0, places=4)
        exec_mock.assert_called_once()

    async def test_probe_media_info_ffmpeg_fallback_fps_and_tbr(self) -> None:
        stderr_fps = (
            b"Input #0, mov,mp4, from '/tmp/a.mp4':\n"
            b"  Duration: 00:02:05.50, start: 0.000000, bitrate: 1000 kb/s\n"
            b"  Stream #0:0: Video: h264, yuv420p, 1280x720, 25 fps, 25 tbr\n"
        )
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
                with mock.patch("asyncio.create_subprocess_exec", return_value=_FakeProc(stderr_data=stderr_fps)):
                    dur, fps = await self.tools._probe_media_info("/tmp/a.mp4")
        self.assertAlmostEqual(dur, 125.5, places=3)
        self.assertAlmostEqual(fps, 25.0, places=3)

        stderr_tbr = (
            b"  Duration: 00:00:10.00, bitrate: 500 kb/s\n"
            b"  Stream #0:0: Video: h264, yuv420p, 1280x720, 29.97 tbr, 30k tbn\n"
        )
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
                with mock.patch("asyncio.create_subprocess_exec", return_value=_FakeProc(stderr_data=stderr_tbr)):
                    dur2, fps2 = await self.tools._probe_media_info("/tmp/b.mp4")
        self.assertAlmostEqual(dur2, 10.0, places=3)
        self.assertAlmostEqual(fps2, 29.97, places=3)

    async def test_extract_media_segment_bytes_ffmpeg_flags(self) -> None:
        captured_cmds: List[Tuple[Any, ...]] = []

        async def _fake_exec(*cmd, **kwargs):
            captured_cmds.append(cmd)
            return _FakeProc(stdout_data=b"FAKE_MEDIA_BYTES", returncode=0)

        with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
            with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                data1, mime1, code1, _ = await self.tools._extract_media_segment_bytes(
                    "/tmp/v.mp4", "video/mp4", 0.0, 20.0, 1024 * 1024, target_fps=1.0
                )
                data8, mime8, code8, _ = await self.tools._extract_media_segment_bytes(
                    "/tmp/v.mp4", "video/mp4", 10.0, 20.0, 1024 * 1024, target_fps=8.0
                )
                data_aud, mime_aud, code_aud, _ = await self.tools._extract_media_segment_bytes(
                    "/tmp/a.mp3", "audio/mp3", 5.0, 15.0, 1024 * 1024, target_fps=8.0
                )

        self.assertEqual((code1, mime1, data1), (0, "video/mp4", b"FAKE_MEDIA_BYTES"))
        self.assertEqual((code8, mime8, data8), (0, "video/mp4", b"FAKE_MEDIA_BYTES"))
        self.assertEqual((code_aud, mime_aud, data_aud), (0, "audio/mp3", b"FAKE_MEDIA_BYTES"))

        cmd_1fps = list(captured_cmds[0])
        self.assertLessEqual(1.0, ECHO_VIDEO_SKIP_NOREF_MAX_FPS)
        self.assertIn("-skip_frame", cmd_1fps)
        self.assertIn("noref", cmd_1fps)
        self.assertIn("fps=1,scale=trunc(iw/2)*2:trunc(ih/2)*2", cmd_1fps)

        cmd_8fps = list(captured_cmds[1])
        self.assertNotIn("-skip_frame", cmd_8fps)
        self.assertIn("fps=8,scale=trunc(iw/2)*2:trunc(ih/2)*2", cmd_8fps)
        g_idx = cmd_8fps.index("-g")
        self.assertEqual(cmd_8fps[g_idx + 1], "16")

        cmd_audio = list(captured_cmds[2])
        self.assertNotIn("-skip_frame", cmd_audio)
        c_idx = cmd_audio.index("-c")
        self.assertEqual(cmd_audio[c_idx + 1], "copy")


class TestMultimediaToolsEndToEnd(unittest.IsolatedAsyncioTestCase):
    """Tests complets de consult_multimedia_file, get_file_metadata et guides."""

    def setUp(self) -> None:
        self.tools = explorer_mod.Tools()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

        self.video_path = os.path.join(self.tmpdir.name, "clip.mp4")
        with open(self.video_path, "wb") as f:
            f.write(b"\x00" * 4096)

        self.audio_path = os.path.join(self.tmpdir.name, "voice.mp3")
        with open(self.audio_path, "wb") as f:
            f.write(b"\x00" * 2048)

        self.img_path = os.path.join(self.tmpdir.name, "photo.png")
        with open(self.img_path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)

        self.txt_path = os.path.join(self.tmpdir.name, "notes.txt")
        with open(self.txt_path, "w", encoding="utf-8") as f:
            f.write("bonjour echo")

        self.pdf_path = os.path.join(self.tmpdir.name, "doc.pdf")
        with open(self.pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n" + b"0" * 2048)

    def _resolve_path_side_effect(self, uid: str, cid: Optional[str], fid: str) -> Optional[str]:
        mapping = {
            "vid": self.video_path,
            "aud": self.audio_path,
            "img": self.img_path,
            "txt": self.txt_path,
            "pdf": self.pdf_path,
        }
        return mapping.get(fid)

    async def test_fast_path_default_fps_no_video_metadata(self) -> None:
        captured_payloads: List[dict] = []

        async def _fake_apollo(payload, uid, metadata, events):
            captured_payloads.append(payload)
            return "Description brute [00:02].", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(60.0, 30.0)):
                with mock.patch.object(self.tools, "_extract_media_segment_bytes") as extract_mock:
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                        res = await self.tools.consult_multimedia_file(file_id="vid")

        extract_mock.assert_not_called()
        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(res["status"]["applied_fps"], ECHO_VIDEO_DEFAULT_FPS)
        self.assertFalse(res["status"]["fps_clamped"])
        part = captured_payloads[0]["contents"][0]["parts"][1]
        self.assertIn("inline_data", part)
        self.assertNotIn("videoMetadata", part)

    async def test_fast_path_custom_fps_preserves_video_metadata_in_client(self) -> None:
        captured_payloads: List[dict] = []

        async def _fake_apollo(payload, uid, metadata, events):
            captured_payloads.append(payload)
            return "Observation 5 fps.", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(60.0, 30.0)):
                with mock.patch.object(self.tools, "_extract_media_segment_bytes") as extract_mock:
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                        res = await self.tools.consult_multimedia_file(file_id="vid", fps=5.0)

        extract_mock.assert_not_called()
        self.assertEqual(res["status"]["applied_fps"], 5.0)
        part = captured_payloads[0]["contents"][0]["parts"][1]
        self.assertEqual(part.get("videoMetadata"), {"fps": 5.0})

        normalized = normalize_contents_for_gemini(captured_payloads[0]["contents"])
        norm_part = normalized[0]["parts"][1]
        self.assertIn("inlineData", norm_part)
        self.assertEqual(norm_part.get("videoMetadata"), {"fps": 5.0})

    async def test_fps_clamping_to_max_and_native(self) -> None:
        async def _fake_apollo(payload, uid, metadata, events):
            return "OK", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                with mock.patch.object(self.tools, "_probe_media_info", return_value=(30.0, 60.0)):
                    res_60 = await self.tools.consult_multimedia_file(file_id="vid", query="Que voit-on ?", fps=60.0)
                with mock.patch.object(self.tools, "_probe_media_info", return_value=(30.0, 12.0)):
                    res_12 = await self.tools.consult_multimedia_file(file_id="vid", query="Que voit-on ?", fps=20.0)
                    res_min = await self.tools.consult_multimedia_file(file_id="vid", query="Que voit-on ?", fps=0.001)

        self.assertEqual(res_60["status"]["applied_fps"], ECHO_VIDEO_MAX_FPS)
        self.assertTrue(res_60["status"]["fps_clamped"])
        self.assertTrue(res_60["status"].get("warnings"))
        self.assertIn("ramené à", res_60["text"])

        self.assertEqual(res_12["status"]["applied_fps"], 12.0)
        self.assertTrue(res_12["status"]["fps_clamped"])
        self.assertTrue(res_12["status"].get("warnings"))

        self.assertEqual(res_min["status"]["applied_fps"], ECHO_VIDEO_MIN_FPS)
        self.assertTrue(res_min["status"]["fps_clamped"])
        self.assertTrue(res_min["status"].get("warnings"))

    async def test_semantic_probe_single_time_range_no_map_reduce(self) -> None:
        apollo_calls: List[dict] = []

        async def _fake_apollo(payload, uid, metadata, events):
            apollo_calls.append(payload)
            return "Objet apparu à [00:05].", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(600.0, 30.0)):
                with mock.patch.object(
                    self.tools,
                    "_extract_media_segment_bytes",
                    return_value=(b"SEGMENT_BYTES", "video/mp4", 0, 20.0),
                ) as extract_mock:
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                        res = await self.tools.consult_multimedia_file(
                            file_id="vid",
                            query="Quel objet apparaît ?",
                            start_time="00:05:00",
                            end_time="00:05:20",
                            fps=4.0,
                        )

        extract_mock.assert_called_once()
        call_args = extract_mock.call_args
        self.assertEqual(call_args.args[2], 300.0)
        self.assertEqual(call_args.args[3], 320.0)
        self.assertEqual(call_args.kwargs["target_fps"], 4.0)
        self.assertEqual(len(apollo_calls), 1)
        self.assertIn("Extrait [00:05:00 - 00:05:20]", res["text"])
        self.assertIn("[00:05:05]", res["text"])

    async def test_high_fps_auto_segmentation_bypasses_fast_path(self) -> None:
        async def _fake_apollo(payload, uid, metadata, events):
            return "Segment OK", "MODEL_APOLLO", "STOP", None

        async def _fake_extract(fpath, mime, s_sec, e_sec, max_bytes, allow_overflow=False, target_fps=1.0):
            return b"SEG", "video/mp4", 0, (e_sec - s_sec)

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(1200.0, 30.0)):
                with mock.patch.object(
                    self.tools, "_extract_media_segment_bytes", side_effect=_fake_extract
                ) as extract_mock:
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                        res = await self.tools.consult_multimedia_file(file_id="vid", fps=10.0)

        # À 10 fps, budget = 2700 / 10 = 270s ; 1200s -> 5 segments via FFmpeg
        self.assertEqual(extract_mock.call_count, 5)
        self.assertEqual(res["status"]["segments"], 5)

    async def test_error_guards_and_non_av_warnings(self) -> None:
        res_excl = await self.tools.consult_multimedia_file(
            file_id="vid", query="q", instruction="instr"
        )
        self.assertEqual(res_excl["status"]["status"], "error")
        self.assertEqual(res_excl["status"]["error_code"], "invalid_arguments")

        res_bad_range = await self.tools.consult_multimedia_file(file_id="vid", query="q", start_time="abc")
        self.assertEqual(res_bad_range["status"]["error_code"], "invalid_time_range")

        res_inv_order = await self.tools.consult_multimedia_file(
            file_id="vid", query="q", start_time="01:00", end_time="00:30"
        )
        self.assertEqual(res_inv_order["status"]["error_code"], "invalid_time_range")

        for bad_fps in (0, -2.0, True, float("nan")):
            res_bad_fps = await self.tools.consult_multimedia_file(file_id="vid", fps=bad_fps)
            self.assertEqual(res_bad_fps["status"]["error_code"], "invalid_fps")

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(60.0, 30.0)):
                res_oob = await self.tools.consult_multimedia_file(file_id="vid", start_time="02:00")
        self.assertEqual(res_oob["status"]["error_code"], "time_range_out_of_bounds")

        async def _fake_apollo(payload, uid, metadata, events):
            return "Image analysée.", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                res_img = await self.tools.consult_multimedia_file(
                    file_id="img", query="Décris", start_time="00:10", end_time="00:20", fps=5.0
                )
        self.assertEqual(res_img["status"]["status"], "success")
        self.assertGreaterEqual(len(res_img["status"].get("warnings", [])), 2)
        self.assertIn("Plage temporelle ignorée", res_img["text"])

    async def test_get_file_metadata_video_audio_text(self) -> None:
        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(95.5, 50.0)):
                res_vid = await self.tools.get_file_metadata(file_id="vid")
            self.assertEqual(res_vid["status"]["duration_sec"], 95.5)
            self.assertEqual(res_vid["status"]["duration_hms"], "00:01:35.500")
            self.assertEqual(res_vid["status"]["native_fps"], 50.0)
            self.assertEqual(res_vid["status"]["max_sampling_fps"], ECHO_VIDEO_MAX_FPS)
            self.assertIn("00:01:35.500", res_vid["text"])
            self.assertIn("50.000", res_vid["text"])

            with mock.patch.object(self.tools, "_probe_media_info", return_value=(42.0, None)):
                res_aud = await self.tools.get_file_metadata(file_id="aud")
            self.assertEqual(res_aud["status"]["duration_sec"], 42.0)
            self.assertNotIn("native_fps", res_aud["status"])

            with mock.patch.object(self.tools, "_probe_media_info") as probe_mock:
                res_txt = await self.tools.get_file_metadata(file_id="txt")
            probe_mock.assert_not_called()
            self.assertEqual(res_txt["status"]["status"], "success")
            self.assertIn("notes.txt", res_txt["text"])

    def test_tool_guides_loaded_with_new_clarifications(self) -> None:
        EchoToolGuidesManager._GUIDES_CACHE = None
        guides = EchoToolGuidesManager.load_all_guides()
        self.assertIn("code_and_files", guides)
        self.assertIn("memory_and_rag", guides)

        caf_body = guides["code_and_files"]["body"]
        self.assertIn("start_time", caf_body)
        self.assertIn("end_time", caf_body)
        self.assertIn("videoMetadata.fps", caf_body)
        self.assertIn("search_sessions_context", caf_body)

        rag_body = guides["memory_and_rag"]["body"]
        self.assertIn("code_and_files", rag_body)
        self.assertIn("consult_multimedia_file", rag_body)

    async def test_call_apollo_passes_no_thoughts_chat_id_and_thinking(self) -> None:
        cascade_calls: List[dict] = []

        async def _fake_cascade(**kwargs):
            cascade_calls.append(kwargs)
            return (
                {"candidates": [{"content": {"parts": [{"text": "Analyse valide."}]}}]},
                "MODEL_APOLLO",
                "STOP",
            )

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(explorer_mod, "dispatch_tool_cascade", side_effect=_fake_cascade):
                res_sensory = await self.tools.consult_multimedia_file(
                    file_id="img",
                    __metadata__={"chat_id": "chat-123"},
                )
                res_probe = await self.tools.consult_multimedia_file(
                    file_id="img",
                    query="Quel texte est affiché ?",
                    __metadata__={"chat_id": "chat-123"},
                )

        self.assertEqual(len(cascade_calls), 2)
        for call_kw, res in zip(cascade_calls, (res_sensory, res_probe)):
            self.assertIs(call_kw.get("include_thoughts"), False)
            self.assertEqual(call_kw.get("chat_id"), "chat-123")
            self.assertEqual(call_kw.get("override_thinking"), ECHO_THINKING_TOOL_SPECIALIST)
            self.assertEqual(res["status"]["status"], "success")
            self.assertEqual(res["echo_tool_multiparts"], [])

    async def test_call_apollo_empty_or_thought_only_or_blocked_returns_error(self) -> None:
        bad_responses = [
            {"promptFeedback": {"blockReason": "SAFETY"}},
            {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
            {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"thought": True, "text": "pensée seule"}]}}]},
        ]

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            for bad_data in bad_responses:
                with mock.patch.object(
                    explorer_mod,
                    "dispatch_tool_cascade",
                    return_value=(bad_data, "MODEL_APOLLO", "STOP"),
                ):
                    res_sensory = await self.tools.consult_multimedia_file(file_id="img")
                    res_probe = await self.tools.consult_multimedia_file(file_id="img", query="Que voit-on ?")

                for res in (res_sensory, res_probe):
                    self.assertEqual(res["status"]["status"], "error")
                    self.assertEqual(res["status"]["error_code"], "multimodal_analysis_error")

    async def test_read_multimedia_mime_specific_prompts_and_pdf_markers(self) -> None:
        captured_by_fid: dict = {}

        async def _fake_apollo_factory(fid_key: str):
            async def _fake_apollo(payload, uid, metadata, events):
                captured_by_fid[fid_key] = payload
                return f"Contenu {fid_key}", "MODEL_APOLLO", "STOP", None
            return _fake_apollo

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(10.0, 30.0)):
                for fid in ("img", "aud", "vid", "pdf"):
                    fake_fn = await _fake_apollo_factory(fid)
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=fake_fn):
                        res = await self.tools.consult_multimedia_file(file_id=fid)
                    self.assertEqual(res["status"]["status"], "success")

        sys_img = captured_by_fid["img"]["systemInstruction"]["parts"][0]["text"]
        self.assertEqual(sys_img, SYS_EXPLORE_SENSORY_IMAGE.format(filename="photo.png"))
        self.assertNotIn("[HH:MM:SS", sys_img)
        self.assertNotIn("Canal Auditif", sys_img)

        sys_aud = captured_by_fid["aud"]["systemInstruction"]["parts"][0]["text"]
        self.assertEqual(sys_aud, SYS_EXPLORE_SENSORY_AUDIO.format(filename="voice.mp3"))
        self.assertNotIn("Canal Visuel", sys_aud)

        sys_vid = captured_by_fid["vid"]["systemInstruction"]["parts"][0]["text"]
        self.assertEqual(sys_vid, SYS_EXPLORE_SENSORY.format(filename="clip.mp4"))

        sys_pdf = captured_by_fid["pdf"]["systemInstruction"]["parts"][0]["text"]
        self.assertEqual(sys_pdf, SYS_EXPLORE_SENSORY_DOCUMENT.format(filename="doc.pdf"))

        pdf_seg_prompts: List[str] = []

        async def _fake_pdf_segments(fpath, max_bytes):
            yield "___ECHO_STREAM_FILE___pdf_seg1___", "application/pdf", 0.0, "Pages 1-2/4", True
            yield "___ECHO_STREAM_FILE___pdf_seg2___", "application/pdf", 0.0, "Pages 3-4/4", False

        async def _fake_pdf_apollo(payload, uid, metadata, events):
            pdf_seg_prompts.append(payload["contents"][0]["parts"][0]["text"])
            return f"Relevé segment {len(pdf_seg_prompts)}.", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools.valves, "MAX_MULTIMODAL_SIZE_KB", 1):
                with mock.patch.object(self.tools, "_iter_pdf_memory_segments", side_effect=_fake_pdf_segments):
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_pdf_apollo):
                        res_pdf_multi = await self.tools.consult_multimedia_file(file_id="pdf")

        self.assertEqual(res_pdf_multi["status"]["status"], "success")
        self.assertEqual(res_pdf_multi["status"]["segments"], 2)
        self.assertEqual(len(pdf_seg_prompts), 2)
        for seg_p in pdf_seg_prompts:
            self.assertNotIn("00:00:00", seg_p)
        self.assertIn("#### 📄 Pages 1-2/4", res_pdf_multi["text"])
        self.assertIn("#### 📄 Pages 3-4/4", res_pdf_multi["text"])
        self.assertNotIn("#### ⏱️", res_pdf_multi["text"])

    async def test_semantic_probe_reduce_fallback_records_warning(self) -> None:
        call_idx = 0

        async def _fake_apollo(payload, uid, metadata, events):
            nonlocal call_idx
            call_idx += 1
            if call_idx <= 2:
                return f"Note segment {call_idx}.", "MODEL_APOLLO", "STOP", None
            return None, "MODEL_APOLLO", None, "Reduce timeout"

        async def _fake_extract(fpath, mime, s_sec, e_sec, max_bytes, allow_overflow=False, target_fps=1.0):
            return b"SEG", "video/mp4", 0, (e_sec - s_sec)

        with mock.patch.object(self.tools, "_resolve_extended_file_path", side_effect=self._resolve_path_side_effect):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(500.0, 30.0)):
                with mock.patch.object(self.tools, "_extract_media_segment_bytes", side_effect=_fake_extract):
                    with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                        res = await self.tools.consult_multimedia_file(
                            file_id="vid",
                            query="Résume les scènes clés.",
                            fps=10.0,
                        )

        self.assertEqual(call_idx, 3)
        self.assertEqual(res["status"]["status"], "success")
        self.assertIs(res["status"].get("reduce_fallback"), True)
        warnings = res["status"].get("warnings") or []
        self.assertTrue(any("Reduce timeout" in w for w in warnings))
        self.assertIn("Reduce timeout", res["text"])
        self.assertEqual(res["echo_tool_multiparts"], [])

    def test_unbox_tool_output_ignores_thought_multiparts_keeps_media(self) -> None:
        parts = echo_core.unbox_tool_output(
            name="consult_multimedia_file",
            content={
                "text": "Résultat propre",
                "status": {"status": "success"},
                "echo_tool_multiparts": [
                    {"type": "thought", "content": "secret thought"},
                    {"type": "media", "mime_type": "image/png", "data": "QUJD"},
                ],
            },
            model_id="MODEL_APOLLO",
        )
        self.assertEqual(len(parts), 2)
        func_resp = parts[0]["functionResponse"]["response"]
        self.assertNotIn("tool_thought", func_resp)
        self.assertEqual(func_resp.get("result"), "Résultat propre")
        self.assertEqual(
            parts[1],
            {"inlineData": {"mimeType": "image/png", "data": "QUJD"}},
        )


class _FakeStream:
    def __init__(self, data: bytes, chunk_size: int = 65536) -> None:
        self._data = data
        self._pos = 0
        self._chunk_size = chunk_size

    async def read(self, n: int = 65536) -> bytes:
        if self._pos >= len(self._data):
            return b""
        step = min(n, self._chunk_size)
        chunk = self._data[self._pos:self._pos + step]
        self._pos += len(chunk)
        return chunk


class _FakeProcWithStderr:
    def __init__(self, stdout_data: bytes = b"", stderr_data: bytes = b"", returncode: int = 0) -> None:
        self.stdout = _FakeStream(stdout_data)
        self.stderr = _FakeStream(stderr_data)
        self._stdout_data = stdout_data
        self._stderr_data = stderr_data
        self.returncode = returncode
        self.killed = False

    async def communicate(self) -> Tuple[bytes, bytes]:
        return self._stdout_data, self._stderr_data

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode


class TestMuxerSelectionAndErrorPropagation(unittest.IsolatedAsyncioTestCase):
    """Vérifie le choix du muxer FFmpeg face aux MIMEs normalisés Gemini et la visibilité des échecs de segment."""

    def setUp(self) -> None:
        self.tools = explorer_mod.Tools()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

        self.m4a_path = os.path.join(self.tmpdir.name, "podcast.m4a")
        with open(self.m4a_path, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 4096)

    def test_muxer_prioritizes_extension_over_gemini_normalized_mime(self) -> None:
        cases = [
            ("audio/m4a", ".m4a", ["-f", "adts"], "audio/aac"),
            ("audio/m4a", ".M4A", ["-f", "adts"], "audio/aac"),
            ("audio/aac", ".aac", ["-f", "adts"], "audio/aac"),
            ("audio/ogg", ".ogg", ["-f", "ogg"], "audio/ogg"),
            ("audio/opus", ".opus", ["-f", "ogg"], "audio/ogg"),
            ("audio/flac", ".flac", ["-f", "flac"], "audio/flac"),
            ("audio/wav", ".wav", ["-f", "wav"], "audio/wav"),
            ("audio/mpeg", ".mp3", ["-f", "mp3"], "audio/mp3"),
            ("audio/mp3", ".mp3", ["-f", "mp3"], "audio/mp3"),
            ("audio/mp4", "", ["-f", "adts"], "audio/aac"),
            ("audio/m4a", "", ["-f", "adts"], "audio/aac"),
            ("video/mp4", ".webm", ["-f", "matroska"], "video/webm"),
            ("video/mp4", ".mkv", ["-f", "matroska"], "video/webm"),
            ("video/mp4", ".mp4", ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "5000000"], "video/mp4"),
        ]
        for mime, ext, expected_args, expected_mime in cases:
            with self.subTest(mime=mime, ext=ext):
                args, out_mime = self.tools._get_ffmpeg_muxer_and_mime(mime, ext)
                self.assertEqual(args, expected_args)
                self.assertEqual(out_mime, expected_mime)

    def test_get_gemini_mime_returns_native_audio_mimes(self) -> None:
        expected = {
            ".aac": "audio/aac",
            ".flac": "audio/flac",
            ".ogg": "audio/ogg",
            ".m4a": "audio/m4a",
            ".opus": "audio/opus",
            ".mp3": "audio/mpeg",
        }
        for ext, expected_mime in expected.items():
            with self.subTest(ext=ext):
                fpath = os.path.join(self.tmpdir.name, f"sample{ext}")
                with open(fpath, "wb") as f:
                    f.write(b"\x00" * 32)
                mime, supported = get_gemini_mime(fpath)
                self.assertTrue(supported)
                self.assertEqual(mime, expected_mime)

    async def test_m4a_time_range_uses_adts_not_mp3_and_passes_audio_aac(self) -> None:
        mime, supported = get_gemini_mime(self.m4a_path)
        self.assertTrue(supported)
        self.assertEqual(mime, "audio/m4a")

        captured_cmds: List[Tuple[Any, ...]] = []
        captured_payloads: List[dict] = []

        async def _fake_exec(*cmd, **kwargs):
            captured_cmds.append(cmd)
            return _FakeProcWithStderr(stdout_data=b"\xff\xf1\x50\x80ADTS_BYTES", returncode=0)

        async def _fake_apollo(payload, uid, metadata, events):
            captured_payloads.append(payload)
            return "Extrait audio transcrit [00:05].", "MODEL_APOLLO", "STOP", None

        with mock.patch.object(self.tools, "_resolve_extended_file_path", return_value=self.m4a_path):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(1105.107, None)):
                with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
                    with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                        with mock.patch.object(self.tools, "_call_apollo_with_heartbeat", side_effect=_fake_apollo):
                            res = await self.tools.consult_multimedia_file(
                                file_id="m4a-id",
                                query="Que dit le présentateur ?",
                                start_time="00:00",
                                end_time="02:30",
                            )

        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(len(captured_cmds), 1)
        cmd = list(captured_cmds[0])
        f_idx = cmd.index("-f")
        self.assertEqual(cmd[f_idx + 1], "adts")
        media_part = captured_payloads[0]["contents"][0]["parts"][1]
        self.assertEqual(media_part["inline_data"]["mime_type"], "audio/aac")

    async def test_ffmpeg_failure_logs_warning_and_returns_multimodal_analysis_error(self) -> None:
        err_bytes = b"[mp3 @ 0x1] Invalid audio stream. Exactly one MP3 audio stream is required.\n"

        async def _fake_exec(*cmd, **kwargs):
            return _FakeProcWithStderr(stdout_data=b"", stderr_data=err_bytes, returncode=234)

        with mock.patch.object(self.tools, "_resolve_extended_file_path", return_value=self.m4a_path):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(1105.107, None)):
                with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
                    with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                        with self.assertLogs("ECHO-FILE-EXPLORER", level="WARNING") as cm:
                            res = await self.tools.consult_multimedia_file(
                                file_id="m4a-id",
                                query="Résume cet extrait.",
                                start_time="14:10",
                                end_time="18:26",
                            )

        self.assertEqual(res["status"]["status"], "error")
        self.assertEqual(res["status"]["error_code"], "multimodal_analysis_error")
        self.assertIn("Invalid audio stream", res["text"])
        self.assertIn("rc=234", res["text"])
        self.assertTrue(any("Invalid audio stream" in line for line in cm.output))

    async def test_segment_analysis_error_and_exception_log_warning(self) -> None:
        async def _fake_extract(fpath, mime, s_sec, e_sec, max_bytes, allow_overflow=False, target_fps=1.0):
            return b"SEG_BYTES", "audio/aac", 0, (e_sec - s_sec)

        with mock.patch.object(self.tools, "_resolve_extended_file_path", return_value=self.m4a_path):
            with mock.patch.object(self.tools, "_probe_media_info", return_value=(300.0, None)):
                with mock.patch.object(self.tools, "_extract_media_segment_bytes", side_effect=_fake_extract):
                    with mock.patch.object(
                        self.tools,
                        "_call_apollo_with_heartbeat",
                        return_value=(None, "MODEL_APOLLO", None, "boom_apollo"),
                    ):
                        with self.assertLogs("ECHO-FILE-EXPLORER", level="WARNING") as cm_err:
                            res_err = await self.tools.consult_multimedia_file(
                                file_id="m4a-id",
                                query="Transcris.",
                                start_time="00:00",
                                end_time="01:00",
                            )

                    with mock.patch.object(
                        self.tools,
                        "_call_apollo_with_heartbeat",
                        side_effect=RuntimeError("boom_exc"),
                    ):
                        with self.assertLogs("ECHO-FILE-EXPLORER", level="WARNING") as cm_exc:
                            res_exc = await self.tools.consult_multimedia_file(
                                file_id="m4a-id",
                                query="Transcris.",
                                start_time="00:00",
                                end_time="01:00",
                            )

        self.assertEqual(res_err["status"]["error_code"], "multimodal_analysis_error")
        self.assertIn("boom_apollo", res_err["text"])
        self.assertTrue(any("boom_apollo" in line for line in cm_err.output))

        self.assertEqual(res_exc["status"]["error_code"], "multimodal_analysis_error")
        self.assertIn("boom_exc", res_exc["text"])
        self.assertTrue(any("boom_exc" in line for line in cm_exc.output))

    async def test_empty_tail_eof_after_valid_segment_does_not_fail(self) -> None:
        calls = 0

        async def _fake_exec(*cmd, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return _FakeProcWithStderr(stdout_data=b"VALID_AUDIO", returncode=0)
            return _FakeProcWithStderr(stdout_data=b"", stderr_data=b"", returncode=0)

        with mock.patch.object(self.tools, "_ensure_ffmpeg_bin", return_value="/usr/bin/ffmpeg"):
            with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                with mock.patch.object(self.tools.valves, "MAX_MULTIMODAL_SIZE_KB", 1):
                    segs = []
                    # file_size=4120 > max_bytes=1024 ; dur=16.0 => step_sec=max(15, ...) => seg1 [0..15], tail [15..16] (span=1.0)
                    async for seg in self.tools._iter_in_memory_segments(
                        self.m4a_path,
                        "audio/m4a",
                        start_sec=0.0,
                        end_sec=16.0,
                        duration=16.0,
                    ):
                        segs.append(seg)
                        if seg[0].startswith("___ECHO_STREAM_MEM___"):
                            explorer_mod.release_memory_stream(seg[0])

        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0][1], "audio/aac")
        self.assertEqual(calls, 2)


if __name__ == "__main__":
    unittest.main()
