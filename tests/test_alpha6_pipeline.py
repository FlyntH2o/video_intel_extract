"""0.1.3-alpha.6 阶段一 4K 抽帧重构的离线基准、阈值校准与 PyAV+DirectML 冒烟。"""
from __future__ import annotations

import logging
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
import cv2
import numpy as np

from hatldw import video_intel_extract as video

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FPS, FRAMES, W, H = 30, 300, 3840, 2160
CUT_TIMES = [2.0, 5.0, 8.0]


def synth_frame(i: int) -> np.ndarray:
    scene = 0 if i < 60 else 1 if i < 150 else 2 if i < 240 else 3
    bg = [(40, 60, 140), (60, 185, 90), (205, 120, 45), (65, 45, 170)][scene]
    img = np.empty((H, W, 3), dtype=np.uint8)
    img[:] = bg
    x = (i * 9) % (W - 900)
    cv2.rectangle(img, (x, 180), (x + 900, 900), (240, 240, 240), -1)
    cv2.circle(img, (W - 500 - (i * 5) % 300, 1200), 260, (20, 20, 20), -1)
    for k in range(6):
        x0 = (k * 640 + i * 3) % W
        cv2.line(img, (x0, 1000), ((x0 + 1200) % W, 1500), (255, 255, 255), 18)
    y0 = int(H * 0.80)
    cv2.rectangle(img, (0, y0), (W, H), (0, 0, 0), -1)
    shift = (i * 37) % 192
    for bx in range(-192, W + 192, 96):
        x1 = bx - shift
        cv2.rectangle(img, (x1, y0 + 30), (x1 + 48, y0 + 240), (255, 255, 255), -1)
    row2 = (i * 53) % 240
    for bx in range(-240, W + 240, 240):
        cv2.rectangle(img, (bx - row2, y0 + 270), (bx - row2 + 120, H - 8), (230, 230, 230), -1)
    cv2.putText(img, f"SUBTITLE {i:03d}", ((i * 41) % (W - 900), H - 20),
                cv2.FONT_HERSHEY_SIMPLEX, 6.0, (255, 255, 255), 14, cv2.LINE_AA)
    return img


def hit_errors(cuts: list[float], truth: list[float]) -> tuple[int, list[float]]:
    errors = []
    hits = 0
    for t in truth:
        err = min((abs(c - t) for c in cuts), default=99.0)
        errors.append(round(err, 3))
        if err <= 0.1:
            hits += 1
    return hits, errors


def legacy_scan(path: Path, out_dir: Path) -> dict:
    """复刻 alpha.5 的逐帧全分辨率热路径，仅用于同片对照耗时。"""
    from scenedetect import ContentDetector, FrameTimecode

    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    decoded = 0
    cut_times: list[float] = []
    saved = 0
    with av.open(str(path)) as container:
        vstream = container.streams.video[0]
        fps = float(vstream.average_rate or 25.0)
        detector = ContentDetector(threshold=27.0, min_scene_len=max(1, int(round(fps * 0.6))))
        next_sample_ts = 0.0
        last_small = None
        last_hash = None
        last_ts = -1e9
        for decoded, frame in enumerate(container.decode(vstream), start=1):
            ts = float(frame.time) if frame.time is not None else float(decoded - 1) / fps
            bgr = frame.to_ndarray(format="bgr24")
            content = video._crop_content_region(bgr, 0.22)
            gray = cv2.cvtColor(content, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
            hash_b = video.compute_dhash(small)
            blur = video.laplacian_blur_score(gray)
            cuts = detector.process_frame(FrameTimecode(decoded - 1, fps), content) or []
            is_cut = bool(cuts)
            if is_cut:
                cut_times.append(round(ts, 3))
            sample_due = (saved == 0) or (ts + 1e-6 >= next_sample_ts)
            if sample_due:
                next_sample_ts = ts + 1.0
            if not (sample_due or is_cut):
                continue
            gap = ts - last_ts
            if last_small is None:
                keep = True
            else:
                diff = cv2.absdiff(last_small, small)
                diff_score = round(float(np.mean(diff)) / 255.0 * 0.45 + float(np.mean(diff > 22)) * 0.55, 4)
                h_dist = video.hamming_ratio(last_hash, hash_b) if last_hash is not None else 1.0
                strong = is_cut or diff_score >= 0.12 or h_dist >= 0.12
                gap_ok = gap >= 0.55
                blur_ok = blur >= 35.0 or is_cut or diff_score >= 0.35
                keep = gap_ok and blur_ok and (strong or diff_score >= 0.02)
            if keep:
                saved += 1
                video.save_jpeg_safe(frames_dir / f"kf_{saved:04d}.jpg", bgr, 88)
                last_small, last_hash, last_ts = small, hash_b, ts
    return {"decoded": decoded, "cuts": cut_times, "saved": saved}


class Alpha6PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="hatldw_alpha6_")
        cls.work = Path(cls.tmp.name)
        cls.video = cls.work / "synth4k.mp4"
        container = av.open(str(cls.video), mode="w")
        stream = container.add_stream("libx264", rate=FPS)
        cctx = stream.codec_context
        cctx.width, cctx.height, cctx.pix_fmt = W, H, "yuv420p"
        cctx.options = {"preset": "ultrafast", "crf": "23", "g": "30", "bf": "0"}
        for i in range(FRAMES):
            vf = av.VideoFrame.from_ndarray(synth_frame(i), format="bgr24")
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
        container.close()
        cls.small = cls.work / "small.mp4"
        container = av.open(str(cls.small), mode="w")
        stream = container.add_stream("libx264", rate=FPS)
        cctx = stream.codec_context
        cctx.width, cctx.height, cctx.pix_fmt = 320, 180, "yuv420p"
        cctx.options = {"preset": "ultrafast", "crf": "28", "g": "15", "bf": "0"}
        for i in range(60):
            frame = np.full((180, 320, 3), (i * 4) % 255, dtype=np.uint8)
            cv2.putText(frame, str(i), (30, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (255, 255, 255), 3)
            for pkt in stream.encode(av.VideoFrame.from_ndarray(frame, format="bgr24")):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
        container.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_threshold_calibration_on_4k_truth_cuts(self):
        results = {}
        for threshold in (18.0, 22.0, 27.0, 32.0):
            out = self.work / f"thr_{int(threshold)}"
            if out.exists():
                shutil.rmtree(out)
            stats: dict = {}
            with patch.object(video, "SCENE_CUT_THRESHOLD", threshold):
                kfs = video.extract_keyframes(self.video, out, stats_out=stats)
            cuts = stats.get("scene_cuts") or []
            hits, errors = hit_errors(cuts, CUT_TIMES)
            false_cuts = [c for c in cuts if min(abs(c - t) for t in CUT_TIMES) > 0.1]
            results[threshold] = (hits, errors, false_cuts, len(kfs))
            if threshold in (18.0, 22.0, 27.0):
                self.assertEqual(hits, 3, (threshold, cuts))
                self.assertEqual(false_cuts, [], (threshold, cuts))
            if threshold == 27.0:
                self.assertEqual(stats["decoded_frames"], FRAMES)
                self.assertEqual(stats["scan_size"], [320, 180])
                self.assertEqual(stats["skip_frame"], "off")
                self.assertEqual(stats["threshold"], 27.0)
                self.assertTrue(kfs)
                widths = [cv2.imread(str(kf.frame_path)).shape[1] for kf in kfs]
                self.assertTrue(all(w <= 1920 for w in widths), widths)
                self.assertIn(1920, widths)
        self.assertEqual(video.SCENE_CUT_THRESHOLD, 27.0)
        self.assertEqual(results[27.0][0], 3)

    def test_4k_legacy_vs_new_pipeline_speed(self):
        legacy_out = self.work / "legacy_out"
        new_out = self.work / "new_out"
        for out in (legacy_out, new_out):
            if out.exists():
                shutil.rmtree(out)
        t0 = time.perf_counter()
        legacy = legacy_scan(self.video, legacy_out)
        legacy_sec = time.perf_counter() - t0
        stats: dict = {}
        t0 = time.perf_counter()
        kfs = video.extract_keyframes(self.video, new_out, stats_out=stats)
        new_sec = time.perf_counter() - t0
        self.assertEqual(legacy["decoded"], FRAMES)
        self.assertEqual(stats["decoded_frames"], FRAMES)
        self.assertEqual(hit_errors(legacy["cuts"], CUT_TIMES)[0], 3)
        self.assertEqual(hit_errors(stats["scene_cuts"], CUT_TIMES)[0], 3)
        self.assertTrue(kfs)
        self.assertGreater(legacy_sec, 0.05)
        self.assertLess(new_sec, legacy_sec / 3.0, f"legacy={legacy_sec:.2f}s new={new_sec:.2f}s")

    def test_frame_timestamp_chain_and_scan_helpers(self):
        self.assertEqual(video._frame_ts_ticks(SimpleNamespace(best_effort_timestamp=7, pts=5, dts=3)), 7)
        self.assertEqual(video._frame_ts_ticks(SimpleNamespace(best_effort_timestamp=None, pts=5, dts=3)), 5)
        self.assertEqual(video._frame_ts_ticks(SimpleNamespace(best_effort_timestamp=None, pts=None, dts=3)), 3)
        self.assertIsNone(video._frame_ts_ticks(SimpleNamespace(best_effort_timestamp=None, pts=None, dts=None)))
        self.assertEqual(video._scan_size(3840, 2160), (320, 180))
        self.assertEqual(video._scan_size(1920, 1080), (320, 180))
        self.assertEqual(video._scan_size(300, 200), (300, 200))
        sw, sh = video._scan_size(321, 181)
        self.assertEqual(sw, 320)
        self.assertEqual(sh % 2, 0)
        self.assertIsNone(video._estimate_scan_eta(14.9, 50, 100))
        self.assertEqual(video._estimate_scan_eta(20.0, 50, 100), 20.0)
        self.assertEqual(video._estimate_scan_eta(900.0, 50, 100), 900.0)
        self.assertIsNone(video._estimate_scan_eta(20.0, 0, 100))
        self.assertFalse(video.NONREF_BENCHMARK_APPROVED)
        big = np.zeros((2160, 3840, 3), dtype=np.uint8)
        self.assertEqual(video._limit_jpeg_width(big).shape, (1080, 1920, 3))
        small = np.zeros((180, 320, 3), dtype=np.uint8)
        self.assertIs(video._limit_jpeg_width(small), small)

    def test_pyav_auto_early_break_logging_callback_no_deadlock(self):
        result: dict = {}

        class Handler(logging.Handler):
            def __init__(self):
                super().__init__()
                self.records = 0

            def emit(self, record):
                self.records += 1

        def worker():
            handler = Handler()
            logger = logging.getLogger("av")
            old_level = logger.level
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
            try:
                with av.open(str(self.small)) as container:
                    vstream = container.streams.video[0]
                    vstream.thread_type = "AUTO"
                    decoded = 0
                    try:
                        for _frame in container.decode(vstream):
                            decoded += 1
                            if decoded >= 5:
                                break
                    finally:
                        cc = vstream.codec_context
                        if (decoded > 0 and not getattr(container, "closed", False)
                                and getattr(cc, "is_open", False)):
                            cc.flush_buffers()
                result["decoded"] = decoded
                result["thread_type"] = str(vstream.thread_type)
                result["ok"] = True
            except BaseException as exc:  # noqa: BLE001 - 需要把线程内异常带回主线程断言
                result["error"] = repr(exc)
            finally:
                logger.removeHandler(handler)
                logger.setLevel(old_level)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(15)
        self.assertFalse(thread.is_alive(), "PyAV AUTO 提前 break + 日志回调疑似死锁")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["decoded"], 5)
        self.assertIn("AUTO", result["thread_type"])

    def test_pyav_auto_directml_ocr_three_frame_smoke(self):
        if video.RapidOCR is None:
            self.skipTest("RapidOCR not installed")
        provider = video._gpu_provider()
        if not provider:
            self.skipTest("no GPU execution provider")
        out = self.work / "smoke_frames"
        out.mkdir(exist_ok=True)
        items = []
        with av.open(str(self.video)) as container:
            vstream = container.streams.video[0]
            vstream.thread_type = "AUTO"
            reformatter = av.video.reformatter.VideoReformatter()
            try:
                for idx, frame in enumerate(container.decode(vstream)):
                    if idx in (0, 60, 150):
                        _small = reformatter.reformat(
                            frame, width=320, height=180, format="bgr24", interpolation="FAST_BILINEAR"
                        ).to_ndarray(format="bgr24")
                        path = out / f"smoke_{idx}.jpg"
                        video.save_jpeg_safe(path, video._limit_jpeg_width(frame.to_ndarray(format="bgr24")), 88)
                        items.append(video.KeyframeItem(len(items) + 1, idx / FPS, video.fmt_ts(idx / FPS), str(path), 0.2, 100.0))
                    if idx >= 150:
                        break
            finally:
                cc = vstream.codec_context
                if items and not getattr(container, "closed", False) and getattr(cc, "is_open", False):
                    cc.flush_buffers()
        events: list[dict] = []
        result = video.run_local_ocr(items, ocr_device="gpu", progress_cb=events.append, corner_pixel_mask=False)
        self.assertEqual(len(result), 3)
        self.assertTrue(any("GPU" in str(e.get("ocr_device", "")) for e in events), events[:6])


if __name__ == "__main__":
    unittest.main(verbosity=2)
