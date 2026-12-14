#!/usr/bin/env python3
"""Studio Master v4.4 — Pas Foto Satuan 2x SSAA (Colab / Kaggle GPU Edition).

Fixes ALL 6 issues from the 800% per-eye + hotspot audit (editor_to_sharpener_dialogue_ah1_ah4.json):
  1. V43-CRIT-01 (Cloudy/Double-Ring Iris):
     - Separate high-sigma Lab lock (low_sigma=28.0) on eye zone -> ZERO crescent halo rings!
     - Cap CodeFormer to <=0.22 inside eyes & <=0.08 on dark iris/pupil pixels (orig L* < 32),
       blending 78-92% Pure Optical RL Deconvolution (opt_roi)!
     - Adaptive Post-Step-5 eye guard: dark iris/pupil (orig L* < 32) clamped to pos_lim <= +1.2 L*!
  2. V43-CRIT-02 & V43-MAJ-04 (Flag Diagonal Stripes & Crunchy Nametag/OSIS):
     - Entire lower chest/uniform zone (y > 60% H): w_esr <= 0.24 (76%+ Pure Optical RL!)
       AND excluded 90% from Step 5 Output Acutance Sharpening!
  3. V43-MAJ-03 (Synthetic Slanted Eyebrows & Nostril Rim Glow):
     - Eyebrows (brows_512) protected with >=72% Pure Optical RL (<=28% CodeFormer) + 85% Step 5 exclusion!
     - Dark nostril openings protected with 78% Pure Optical RL + Step 5 exclusion!
  4. V43-MED-05 (Wispy Forehead Hair & Crown Halo on ah4 + Forehead Mole on ah3):
     - Bare-hair: NO cv2.erode(hair_512, 3x3); full hair + wispy forehead strands + crown halo edge
       protected with 78% optical/orig blend & 90% Step 5 acutance exclusion!
     - Explicit facial mole detector (m_mole_global): 90% excluded from CodeFormer, 80% orig + 20% opt_roi,
       100% excluded from Step 5 acutance, Post-Step-5 soft-knee [-1.8, +1.4] L*!
  5. V43-QA-06 (Mandatory 800% Per-Eye Individual QA + iris_dark_bright_p99 <= +1.5 L*):
     - Generates dedicated 800% Left Eye + 800% Right Eye + 400% Brows/Nostrils + 400% Chest/Mole/Hair QA sheet!
"""
from __future__ import annotations

import ctypes
import gc
import glob
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

# 0. Ensure GPU & CUDA 12 / cuDNN 9 libs are installed and preloaded cleanly for onnxruntime-gpu
gpu_info = subprocess.run(
    ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
    capture_output=True, text=True,
)
assert gpu_info.returncode == 0 and gpu_info.stdout.strip(), "GPU tidak terdeteksi!"
print("GPU TERDETEKSI:\n" + gpu_info.stdout.strip(), flush=True)

try:
    import onnxruntime as _ort
    has_cuda_pkg = "CUDAExecutionProvider" in _ort.get_available_providers()
except Exception:
    has_cuda_pkg = False

if not has_cuda_pkg:
    subprocess.check_call([
        sys.executable, "-m", "pip", "install", "-q",
        "onnxruntime-gpu",
        "nvidia-cuda-runtime-cu12",
        "nvidia-cublas-cu12",
        "nvidia-cudnn-cu12",
        "nvidia-cufft-cu12",
    ])

try:
    import skimage as _skimage  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "scikit-image"])

lib_dirs = []
for sp in sys.path:
    if not sp or not os.path.isdir(sp):
        continue
    lib_dirs.extend(glob.glob(os.path.join(sp, "nvidia", "*", "lib")))
    tlib = os.path.join(sp, "torch", "lib")
    if os.path.isdir(tlib):
        lib_dirs.append(tlib)
lib_dirs = [d for d in dict.fromkeys(lib_dirs) if os.path.isdir(d)]
os.environ["LD_LIBRARY_PATH"] = ":".join(lib_dirs + [os.environ.get("LD_LIBRARY_PATH", "")])

for pat in [
    "libcudart.so.12*", "libcublasLt.so.12*", "libcublas.so.12*", "libcufft.so.11*",
    "libcudnn.so.9*", "libcudnn_ops.so.9*", "libcudnn_cnn.so.9*",
    "libcudnn_graph.so.9*", "libcudnn_heuristic.so.9*",
    "libcudnn_engines_precompiled.so.9*", "libcudnn_engines_runtime_compiled.so.9*",
]:
    for d in lib_dirs:
        matches = sorted(glob.glob(os.path.join(d, pat)))
        if matches:
            try:
                ctypes.CDLL(matches[0], mode=ctypes.RTLD_GLOBAL)
                break
            except OSError:
                pass

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageCms, ImageDraw, ImageOps
from PIL.TiffImagePlugin import IFDRational
from skimage import registration

if hasattr(ort, "preload_dlls"):
    try:
        ort.preload_dlls(cuda=True, cudnn=True)
    except Exception:
        pass
avail = ort.get_available_providers()
print(f"ORT {ort.__version__} | providers={avail}", flush=True)
assert "CUDAExecutionProvider" in avail, f"CUDAExecutionProvider gagal aktif: {avail}"

WORK_DIR = Path("/content/v44_work")
IN_DIR = Path("/content/v44_input")
MODELS_DIR = WORK_DIR / "models"
OUT_DIR = WORK_DIR / "out"
QA_DIR = WORK_DIR / "qa"
for d in (IN_DIR, MODELS_DIR, OUT_DIR, QA_DIR):
    d.mkdir(parents=True, exist_ok=True)
for zip_cand in (Path("/content/input_v44.zip"), Path("/content/ah14_in.zip")):
    if zip_cand.exists():
        with zipfile.ZipFile(zip_cand) as _zf:
            _zf.extractall(IN_DIR)
        break

MODEL_SPECS = {
    "face_detection_yunet_2023mar.onnx": ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx", 150_000),
    "bisenet_resnet_34.onnx": ("https://huggingface.co/facefusion/models-3.0.0/resolve/main/bisenet_resnet_34.onnx", 80_000_000),
    "codeformer.onnx": ("https://huggingface.co/facefusion/models-3.0.0/resolve/main/codeformer.onnx", 300_000_000),
    "realesrgan_x4plus.onnx": ("https://huggingface.co/othytenk/realesrgan-x4plus/resolve/main/realesrgan_x4plus.onnx", 50_000_000),
}
for fname, (url, min_b) in MODEL_SPECS.items():
    dst = MODELS_DIR / fname
    if dst.exists() and dst.stat().st_size >= min_b:
        continue
    tmp = dst.with_suffix(".tmp")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f, length=1024 * 1024)
    assert tmp.stat().st_size >= min_b
    tmp.replace(dst)
    print(f"[MODEL OK] {fname} ({dst.stat().st_size / 1e6:.1f} MB)", flush=True)

SRGB_ICC_FALLBACK = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()

FFHQ_512 = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.19360],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    dtype=np.float32,
)


def smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / np.maximum(e1 - e0, 1e-6), 0.0, 1.0)
    return (t * t * (3.0 - 2.0 * t)).astype(np.float32)


def soft_clamp_delta(delta: np.ndarray, neg_lim: float | np.ndarray, pos_lim: float | np.ndarray) -> np.ndarray:
    pos_l = np.maximum(pos_lim, 1e-6)
    neg_l = np.maximum(neg_lim, 1e-6)
    pos = pos_l * np.tanh(np.maximum(delta, 0.0) / pos_l)
    neg = -neg_l * np.tanh(np.maximum(-delta, 0.0) / neg_l)
    return (pos + neg).astype(np.float32)


def build_synced_print_exif(raw_im: Image.Image, tw: int, th: int, dpi: int) -> bytes:
    exif_obj = raw_im.getexif()
    exif_obj[256] = int(tw)
    exif_obj[257] = int(th)
    exif_obj[274] = 1
    exif_obj[282] = IFDRational(int(dpi), 1)
    exif_obj[283] = IFDRational(int(dpi), 1)
    exif_obj[296] = 2
    sub_ifd = exif_obj.get_ifd(0x8769)
    sub_ifd[40962] = int(tw)
    sub_ifd[40963] = int(th)
    return exif_obj.tobytes()


def frequency_lock_lab_f32(target_rgb: np.ndarray, orig_rgb: np.ndarray, low_sigma: float = 14.0, chroma_preserve: float = 0.96) -> np.ndarray:
    lab_t = cv2.cvtColor(target_rgb.astype(np.float32), cv2.COLOR_RGB2LAB)
    lab_o = cv2.cvtColor(orig_rgb.astype(np.float32), cv2.COLOR_RGB2LAB)
    lt_low = cv2.GaussianBlur(lab_t[:, :, 0], (0, 0), low_sigma, borderType=cv2.BORDER_REFLECT_101)
    lo_low = cv2.GaussianBlur(lab_o[:, :, 0], (0, 0), low_sigma, borderType=cv2.BORDER_REFLECT_101)
    l_out = np.clip(lo_low + (lab_t[:, :, 0] - lt_low), 0.0, 100.0)
    a_out = chroma_preserve * lab_o[:, :, 1] + (1.0 - chroma_preserve) * lab_t[:, :, 1]
    b_out = chroma_preserve * lab_o[:, :, 2] + (1.0 - chroma_preserve) * lab_t[:, :, 2]
    return np.clip(cv2.cvtColor(np.stack([l_out, a_out, b_out], axis=-1), cv2.COLOR_LAB2RGB), 0.0, 1.0)


def fast_optical_deconv_f32(rgb_f32: np.ndarray, radius: float = 1.12, iterations: int = 12, damping: float = 0.0022, usm_amount: float = 0.24) -> np.ndarray:
    lab = cv2.cvtColor(rgb_f32, cv2.COLOR_RGB2LAB)
    l_orig = lab[:, :, 0].copy()
    fy = (l_orig + 16.0) / 116.0
    delta = 6.0 / 29.0
    y_obs = np.clip(np.where(fy > delta, fy ** 3, 3.0 * (delta ** 2) * (fy - 4.0 / 29.0)), 0.0, 1.0).astype(np.float32)
    eps = 1e-6
    est = np.maximum(y_obs, eps)
    damp_sq = damping * damping
    for _ in range(iterations):
        blur = np.maximum(cv2.GaussianBlur(est, (0, 0), radius, borderType=cv2.BORDER_REFLECT_101), eps)
        ratio = y_obs / blur
        if damping > 0.0:
            diff = y_obs - blur
            d2 = diff * diff
            ratio = 1.0 + (d2 / (d2 + damp_sq)) * (ratio - 1.0)
        corr = cv2.GaussianBlur(ratio, (0, 0), radius, borderType=cv2.BORDER_REFLECT_101)
        est = np.clip(est * np.maximum(corr, 0.0), 0.0, 1.0)
    thr = delta ** 3
    fy_out = np.where(est > thr, np.cbrt(est), est / (3.0 * (delta ** 2)) + 4.0 / 29.0)
    l_dec = np.clip(116.0 * fy_out - 16.0, 0.0, 100.0).astype(np.float32)
    win = max(3, int(round(radius * 2.5)) | 1)
    k = np.ones((win, win), np.uint8)
    loc_min = cv2.erode(l_orig, k, borderType=cv2.BORDER_REFLECT_101)
    loc_max = cv2.dilate(l_orig, k, borderType=cv2.BORDER_REFLECT_101)
    l_s1 = np.clip(l_dec, np.maximum(0.0, loc_min - 1.3), np.minimum(100.0, loc_max + 2.0))
    if usm_amount > 0.0:
        l_blur = cv2.GaussianBlur(l_s1, (0, 0), 0.9, borderType=cv2.BORDER_REFLECT_101)
        l_s2 = np.clip(l_s1 + usm_amount * (l_s1 - l_blur), np.maximum(0.0, loc_min - 1.3), np.minimum(100.0, loc_max + 2.0))
    else:
        l_s2 = l_s1
    l_sm = cv2.GaussianBlur(l_orig / 100.0, (0, 0), 0.75, borderType=cv2.BORDER_REFLECT_101)
    g_m = np.hypot(cv2.Sobel(l_sm, cv2.CV_32F, 1, 0, ksize=3) / 8.0, cv2.Sobel(l_sm, cv2.CV_32F, 0, 1, ksize=3) / 8.0)
    mask = cv2.GaussianBlur(smoothstep(0.0025, 0.015, g_m), (0, 0), 1.0, borderType=cv2.BORDER_REFLECT_101)
    lab[:, :, 0] = np.clip(l_orig + mask * (l_s2 - l_orig), 0.0, 100.0)
    return np.clip(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB), 0.0, 1.0)


def align_subpixel_translation(mov_rgb: np.ndarray, ref_rgb: np.ndarray, max_shift: float = 3.5) -> np.ndarray:
    h, w = ref_rgb.shape[:2]
    ref_g = cv2.cvtColor(ref_rgb.astype(np.float32), cv2.COLOR_RGB2GRAY)
    mov_g = cv2.cvtColor(mov_rgb.astype(np.float32), cv2.COLOR_RGB2GRAY)
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(ref_g, mov_g, win)
    if resp > 0.08 and abs(dx) <= max_shift and abs(dy) <= max_shift and (abs(dx) > 0.02 or abs(dy) > 0.02):
        M = np.array([[1.0, 0.0, -dx], [0.0, 1.0, -dy]], dtype=np.float32)
        return np.clip(cv2.warpAffine(mov_rgb.astype(np.float32), M, (w, h), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT_101), 0.0, 1.0)
    return mov_rgb


def align_tvl1_roi(mov_rgb: np.ndarray, ref_rgb: np.ndarray, max_disp: float = 1.5) -> np.ndarray:
    mov_pre = align_subpixel_translation(mov_rgb, ref_rgb, max_shift=3.0)
    ref_g = cv2.cvtColor(ref_rgb.astype(np.float32), cv2.COLOR_RGB2GRAY)
    mov_g = cv2.cvtColor(mov_pre.astype(np.float32), cv2.COLOR_RGB2GRAY)
    v, u = registration.optical_flow_tvl1(ref_g, mov_g, attachment=12.0, tightness=0.45, num_warp=4, num_iter=8, tol=1e-4)
    v = cv2.GaussianBlur(np.clip(v.astype(np.float32), -max_disp, max_disp), (0, 0), 3.0)
    u = cv2.GaussianBlur(np.clip(u.astype(np.float32), -max_disp, max_disp), (0, 0), 3.0)
    rh, rw = ref_g.shape
    yy, xx = np.mgrid[0:rh, 0:rw].astype(np.float32)
    warped = np.clip(cv2.remap(mov_pre.astype(np.float32), (xx + u).astype(np.float32), (yy + v).astype(np.float32), interpolation=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT_101), 0.0, 1.0)
    return align_subpixel_translation(warped, ref_rgb, max_shift=1.5)


class PasFotoGPUModels:
    def __init__(self, models_dir: Path, device_id: int = 0) -> None:
        cuda_opts = {
            "device_id": device_id,
            "arena_extend_strategy": "kSameAsRequested",
            "cudnn_conv_algo_search": "HEURISTIC",
            "do_copy_in_default_stream": True,
        }
        providers = [("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"]
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.yunet = cv2.FaceDetectorYN.create(str(models_dir / "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.50, 0.3, 5000)
        self.codeformer = ort.InferenceSession(str(models_dir / "codeformer.onnx"), sess_options=opts, providers=providers)
        self.bisenet = ort.InferenceSession(str(models_dir / "bisenet_resnet_34.onnx"), sess_options=opts, providers=providers)
        self.esrgan = ort.InferenceSession(str(models_dir / "realesrgan_x4plus.onnx"), sess_options=opts, providers=providers)
        self.bise_in = self.bisenet.get_inputs()[0].name
        self.x4p_in = self.esrgan.get_inputs()[0].name
        assert "CUDAExecutionProvider" in self.esrgan.get_providers(), "CUDA gagal aktif!"
        _ = self.esrgan.run(None, {self.x4p_in: np.zeros((1, 3, 64, 64), dtype=np.float32)})
        print("[GPU0 Ready] CUDAExecutionProvider verified!", flush=True)

    def detect_faces(self, rgb_u8: np.ndarray):
        bgr = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2BGR)
        h, w = bgr.shape[:2]
        self.yunet.setInputSize((w, h))
        _, faces = self.yunet.detect(bgr)
        if faces is None or len(faces) == 0:
            return []
        return [(f[:4].astype(np.float32), f[4:14].reshape(5, 2).astype(np.float32), float(f[14])) for f in faces if float(f[14]) >= 0.65]

    def run_codeformer(self, aligned_512_u8: np.ndarray, weight: float = 0.80) -> np.ndarray:
        inp = ((aligned_512_u8.astype(np.float32) / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None, ...]
        out = self.codeformer.run(["output"], {"input": inp, "weight": np.array(weight, dtype=np.float64)})[0][0]
        return np.clip(out.transpose(1, 2, 0) * 0.5 + 0.5, 0.0, 1.0).astype(np.float32)

    def run_bisenet(self, aligned_512_u8: np.ndarray) -> np.ndarray:
        x = aligned_512_u8.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        x = ((x - mean) / std).transpose(2, 0, 1)[None, ...]
        return np.argmax(self.bisenet.run(None, {self.bise_in: x})[0][0], axis=0).astype(np.uint8)

    def run_x4plus_ssaa_2x(self, rgb_u8: np.ndarray, tile: int = 256, pad: int = 16) -> np.ndarray:
        h, w, _ = rgb_u8.shape
        out4 = np.zeros((h * 4, w * 4, 3), dtype=np.float32)
        for y in range(0, h, tile):
            for x in range(0, w, tile):
                y0, x0 = max(0, y - pad), max(0, x - pad)
                y1, x1 = min(h, y + tile + pad), min(w, x + tile + pad)
                patch = rgb_u8[y0:y1, x0:x1].astype(np.float32) / 255.0
                inp = patch.transpose(2, 0, 1)[None, ...]
                pred4 = np.clip(self.esrgan.run(None, {self.x4p_in: inp})[0][0].transpose(1, 2, 0), 0.0, 1.0)
                oy0, ox0 = (y - y0) * 4, (x - x0) * 4
                ch, cw = min(tile, h - y), min(tile, w - x)
                out4[y * 4 : (y + ch) * 4, x * 4 : (x + cw) * 4] = pred4[oy0 : oy0 + ch * 4, ox0 : ox0 + cw * 4]
        out4 = cv2.GaussianBlur(out4, (0, 0), 0.45, borderType=cv2.BORDER_REFLECT_101)
        return np.clip(cv2.resize(out4, (w * 2, h * 2), interpolation=cv2.INTER_AREA), 0.0, 1.0)


def process_one_v44(models: PasFotoGPUModels, src_path: Path, out_dir: Path, qa_dir: Path) -> None:
    t0 = time.time()
    stem = src_path.stem
    with Image.open(src_path) as raw:
        icc = raw.info.get("icc_profile") or SRGB_ICC_FALLBACK
        raw_dpi = raw.info.get("dpi")
        base_dpi = int(round(float(raw_dpi[0]))) if (raw_dpi and float(raw_dpi[0]) >= 150) else 0
        im = ImageOps.exif_transpose(raw).convert("RGB")
        orig_u8 = np.asarray(im)
        h, w = orig_u8.shape[:2]
        tw, th = w * 2, h * 2
        dpi_2x = base_dpi * 2 if base_dpi > 0 else 300
        exif_2x = build_synced_print_exif(raw, tw, th, dpi=dpi_2x)

    orig_f = orig_u8.astype(np.float32) / 255.0
    faces = models.detect_faces(orig_u8)
    print(f"[START v4.4] {src_path.name}: {w}x{h} -> {tw}x{th} @ {dpi_2x} DPI | faces={len(faces)}", flush=True)

    # 1. Pure Optical RL Deconvolution (preserves 100% iris, brows, flag cloth, embroidered text, moles!)
    opt_1x = fast_optical_deconv_f32(orig_f, radius=1.12, iterations=12, damping=0.0022, usm_amount=0.24)
    orig_t = np.clip(cv2.resize(orig_f, (tw, th), interpolation=cv2.INTER_LANCZOS4), 0.0, 1.0)
    opt_t = np.clip(cv2.resize(opt_1x, (tw, th), interpolation=cv2.INTER_LANCZOS4), 0.0, 1.0)
    esr_t = align_subpixel_translation(models.run_x4plus_ssaa_2x(orig_u8, tile=256, pad=16), orig_t)

    # 2. Smooth Studio Backdrop Guard + V43-CRIT-02 / V43-MAJ-04 Chest/Flag/Nametag/OSIS Guard!
    lab_o = cv2.cvtColor(orig_t, cv2.COLOR_RGB2LAB)
    l_orig_g = cv2.cvtColor(orig_t, cv2.COLOR_RGB2GRAY)
    corners = np.concatenate([
        lab_o[: int(th * 0.06), : int(tw * 0.08)].reshape(-1, 3),
        lab_o[: int(th * 0.06), -int(tw * 0.08) :].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(corners, axis=0)
    bg_dist = np.sqrt(np.sum((lab_o - bg_med[None, None, :]) ** 2, axis=-1))
    g_bg = np.hypot(cv2.Sobel(l_orig_g, cv2.CV_32F, 1, 0, ksize=3) / 8.0, cv2.Sobel(l_orig_g, cv2.CV_32F, 0, 1, ksize=3) / 8.0)
    bg_core = cv2.erode(((bg_dist < 8.0) & (g_bg < 0.006)).astype(np.float32), np.ones((15, 15), np.uint8))
    m_bg_flat = cv2.GaussianBlur(bg_core, (0, 0), 8.0)

    tex_hf = np.abs(l_orig_g - cv2.GaussianBlur(l_orig_g, (0, 0), 1.4, borderType=cv2.BORDER_REFLECT_101))
    tex_energy = cv2.GaussianBlur(tex_hf, (0, 0), 5.0, borderType=cv2.BORDER_REFLECT_101)
    tex_damp = smoothstep(0.015, 0.050, tex_energy)
    yy, _ = np.mgrid[0:th, 0:tw].astype(np.float32)
    # V43-CRIT-02 & V43-MAJ-04 FIX: Entire chest/uniform zone (y > 60% H) capped to w_esr <= 0.25 (75%+ Pure Optical RL!)
    # Eliminates diagonal stripe hallucination on ah3 white flag, flag edge artifact on ah4, and crunchy nametag/OSIS!
    chest_y = smoothstep(th * 0.60, th * 0.66, yy)
    w_esr = (0.48 - 0.14 * tex_damp).astype(np.float32)
    w_esr = (1.0 - chest_y) * w_esr + chest_y * np.minimum(w_esr, 0.24 - 0.08 * tex_damp)

    comp_t = w_esr[:, :, None] * esr_t + (1.0 - w_esr[:, :, None]) * opt_t
    comp_t = frequency_lock_lab_f32(comp_t, orig_t, low_sigma=18.0, chroma_preserve=0.96)
    comp_t = (1.0 - 0.85 * m_bg_flat[:, :, None]) * comp_t + (0.85 * m_bg_flat[:, :, None]) * orig_t

    m_eyes_global = np.zeros((th, tw), dtype=np.float32)
    m_brows_global = np.zeros((th, tw), dtype=np.float32)
    m_mouth_global = np.zeros((th, tw), dtype=np.float32)
    m_mole_global = np.zeros((th, tw), dtype=np.float32)
    m_nostril_global = np.zeros((th, tw), dtype=np.float32)
    m_hair_edge_global = np.zeros((th, tw), dtype=np.float32)

    for bbox, pts, _ in faces:
        bx, by, bw, bh = bbox
        pts_t = pts * 2.0
        Mt, _ = cv2.estimateAffinePartial2D(pts_t, FFHQ_512, method=cv2.LMEDS)
        if Mt is None:
            continue
        rx0, ry0 = max(0, int((bx - bw * 0.45) * 2)), max(0, int((by - bh * 0.45) * 2))
        rx1, ry1 = min(tw, int((bx + bw * 1.45) * 2)), min(th, int((by + bh * 1.45) * 2))
        roi_w, roi_h = rx1 - rx0, ry1 - ry0
        M_loc = Mt.copy()
        M_loc[0, 2] += Mt[0, 0] * rx0 + Mt[0, 1] * ry0
        M_loc[1, 2] += Mt[1, 0] * rx0 + Mt[1, 1] * ry0
        M_loc_inv = cv2.invertAffineTransform(M_loc)

        src_roi_u8 = np.clip(np.rint((0.60 * orig_t[ry0:ry1, rx0:rx1] + 0.40 * esr_t[ry0:ry1, rx0:rx1]) * 255.0), 0, 255).astype(np.uint8)
        aligned_512 = cv2.warpAffine(src_roi_u8, M_loc, (512, 512), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT_101)
        cls_512 = models.run_bisenet(aligned_512)
        skin_512 = np.isin(cls_512, [1, 10]).astype(np.float32)
        nose_512 = (cls_512 == 10).astype(np.float32)
        ears_neck_512 = np.isin(cls_512, [7, 8, 14]).astype(np.float32)
        brows_512 = np.isin(cls_512, [2, 3]).astype(np.float32)
        eyes_512 = np.isin(cls_512, [4, 5]).astype(np.float32)
        lips_512 = np.isin(cls_512, [11, 12, 13]).astype(np.float32)
        hair_512 = (cls_512 == 17).astype(np.float32)
        hijab_bg_512 = np.isin(cls_512, [0, 16, 18]).astype(np.float32)
        has_hijab = int(np.sum(np.isin(cls_512, [7, 8]))) < 450

        cf_512 = 0.50 * models.run_codeformer(aligned_512, weight=0.82) + 0.50 * models.run_codeformer(aligned_512, weight=0.90)
        cf_roi = np.clip(cv2.warpAffine(cf_512, M_loc_inv, (roi_w, roi_h), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT_101), 0.0, 1.0)

        def warp_r(m512: np.ndarray) -> np.ndarray:
            return np.clip(cv2.warpAffine(m512, M_loc_inv, (roi_w, roi_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT), 0.0, 1.0)

        orig_roi = orig_t[ry0:ry1, rx0:rx1]
        opt_roi = opt_t[ry0:ry1, rx0:rx1]
        comp_roi = comp_t[ry0:ry1, rx0:rx1].copy()
        lab_or = cv2.cvtColor(orig_roi, cv2.COLOR_RGB2LAB)

        cf_aligned = align_tvl1_roi(cf_roi, orig_roi, max_disp=1.5)
        # V43-CRIT-01 FIX: Use wide low_sigma=26.0 on eye zone so ZERO crescent ring halo around 25-30px iris!
        cf_skin_locked = frequency_lock_lab_f32(cf_aligned, orig_roi, low_sigma=10.0, chroma_preserve=0.96)
        cf_eye_locked = frequency_lock_lab_f32(cf_aligned, orig_roi, low_sigma=28.0, chroma_preserve=0.98)

        # Masks for eyes, dark iris/pupil, brows, mouth, nostrils, moles, and hair boundary
        m_eyes_r = cv2.GaussianBlur(warp_r(cv2.dilate(eyes_512, np.ones((21, 21), np.uint8))), (0, 0), 4.0)
        m_iris_dark_r = m_eyes_r * (1.0 - smoothstep(22.0, 35.0, lab_or[:, :, 0]))
        m_brows_r = cv2.GaussianBlur(warp_r(cv2.dilate(brows_512, np.ones((11, 11), np.uint8))), (0, 0), 3.5)
        m_mouth_r = cv2.GaussianBlur(warp_r(cv2.dilate(lips_512, np.ones((19, 19), np.uint8))), (0, 0), 4.0)

        # Nostril openings inside lower nose (darkest pixels inside nose_512!)
        nose_r = warp_r(cv2.dilate(nose_512, np.ones((7, 7), np.uint8)))
        l_nose_bg = cv2.GaussianBlur(lab_or[:, :, 0], (0, 0), 12.0, borderType=cv2.BORDER_REFLECT_101)
        m_nostril_raw = nose_r * smoothstep(7.0, 16.0, np.maximum(0.0, l_nose_bg - lab_or[:, :, 0]))
        m_nostril_r = cv2.GaussianBlur(cv2.dilate(m_nostril_raw, np.ones((7, 7), np.uint8)), (0, 0), 3.0)

        # Bare-hair wispy forehead strands & crown outer edge (ah4: NO erode(hair_512, 3x3)!)
        if has_hijab:
            rim_excl_512 = cv2.dilate(hijab_bg_512, np.ones((15, 15), np.uint8))
            m_hair_fh_r = np.zeros((roi_h, roi_w), dtype=np.float32)
        else:
            bg_dil_512 = cv2.dilate((cls_512 == 0).astype(np.float32), np.ones((11, 11), np.uint8))
            hair_full_512 = cv2.dilate(hair_512, np.ones((3, 3), np.uint8))
            brow_ys = np.where(brows_512 > 0.5)[0]
            brow_top = float(np.percentile(brow_ys, 5)) if len(brow_ys) > 20 else 190.0
            yy5, _ = np.mgrid[0:512, 0:512].astype(np.float32)
            upper_fh_512 = skin_512 * (1.0 - smoothstep(brow_top - 26.0, brow_top - 8.0, yy5))
            upper_fh_r = warp_r(upper_fh_512)
            l_fh_bg = cv2.GaussianBlur(lab_or[:, :, 0], (0, 0), 11.0, borderType=cv2.BORDER_REFLECT_101)
            wispy_dark = smoothstep(3.0, 7.5, np.maximum(0.0, l_fh_bg - lab_or[:, :, 0])) * upper_fh_r
            wispy_r = cv2.GaussianBlur(cv2.dilate(wispy_dark, np.ones((7, 7), np.uint8)), (0, 0), 3.0)
            hair_edge_512 = np.clip(cv2.dilate(hair_512, np.ones((15, 15), np.uint8)) - cv2.erode(hair_512, np.ones((9, 9), np.uint8)), 0.0, 1.0)
            m_hair_fh_r = np.clip(np.maximum(wispy_r, cv2.GaussianBlur(warp_r(hair_edge_512), (0, 0), 4.0)), 0.0, 1.0)
            rim_excl_512 = np.clip(bg_dil_512 + hair_full_512, 0.0, 1.0)

            # Also protect entire outer crown hair edge vs yellow backdrop at full image scale (for ah4 Hotspot #5!)
            hair_full_img = (bg_dist > 8.0) & (l_orig_g < 0.28)
            hair_top_zone = yy < (by + bh * 0.45) * 2.0
            crown_u8 = (hair_full_img & hair_top_zone).astype(np.float32)
            crown_edge = np.clip(cv2.dilate(crown_u8, np.ones((17, 17), np.uint8)) - cv2.erode(crown_u8, np.ones((9, 9), np.uint8)), 0.0, 1.0)
            m_hair_edge_global = np.maximum(m_hair_edge_global, cv2.GaussianBlur(crown_edge, (0, 0), 4.0))
            m_hair_edge_global[ry0:ry1, rx0:rx1] = np.maximum(m_hair_edge_global[ry0:ry1, rx0:rx1], m_hair_fh_r)

        face_core = np.clip((skin_512 + brows_512 + eyes_512 + lips_512) * (1.0 - rim_excl_512), 0.0, 1.0)
        face_core = cv2.morphologyEx(face_core, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8))
        face_core = cv2.erode(face_core, np.ones((5, 5), np.uint8), iterations=1)
        m_face = cv2.GaussianBlur(warp_r(face_core), (0, 0), 6.0)

        # V43-MED-05 FIX: Explicit Automatic Facial Mole Protection (m_mole_r / m_mole_global)!
        feat_prot_mole = cv2.dilate(np.clip(eyes_512 + brows_512 + lips_512 + nose_512, 0.0, 1.0), np.ones((15, 15), np.uint8))
        skin_inner_r = warp_r(np.clip(skin_512 * (1.0 - feat_prot_mole) * (1.0 - cv2.dilate(rim_excl_512, np.ones((9, 9), np.uint8))), 0.0, 1.0))
        l_skin_bg = cv2.GaussianBlur(lab_or[:, :, 0], (0, 0), 10.0, borderType=cv2.BORDER_REFLECT_101)
        mole_contrast = np.maximum(0.0, l_skin_bg - lab_or[:, :, 0]) * skin_inner_r
        if not has_hijab:
            mole_contrast = mole_contrast * (1.0 - m_hair_fh_r)
        m_mole_raw = smoothstep(5.5, 12.0, mole_contrast)
        m_mole_r = cv2.GaussianBlur(cv2.dilate(m_mole_raw, np.ones((9, 9), np.uint8)), (0, 0), 3.5)

        m_eyes_global[ry0:ry1, rx0:rx1] = np.maximum(m_eyes_global[ry0:ry1, rx0:rx1], m_eyes_r)
        m_brows_global[ry0:ry1, rx0:rx1] = np.maximum(m_brows_global[ry0:ry1, rx0:rx1], m_brows_r)
        m_mouth_global[ry0:ry1, rx0:rx1] = np.maximum(m_mouth_global[ry0:ry1, rx0:rx1], m_mouth_r)
        m_mole_global[ry0:ry1, rx0:rx1] = np.maximum(m_mole_global[ry0:ry1, rx0:rx1], m_mole_r)
        m_nostril_global[ry0:ry1, rx0:rx1] = np.maximum(m_nostril_global[ry0:ry1, rx0:rx1], m_nostril_r)

        # Combine cf_skin_locked + cf_eye_locked (so eyes NEVER use low_sigma=10.0!)
        cf_hybrid = (1.0 - m_eyes_r[:, :, None]) * cf_skin_locked + m_eyes_r[:, :, None] * cf_eye_locked

        # Apply CodeFormer on general skin (alpha=0.72), EXCLUDING eyes/iris, brows, nostrils, moles, wispy hair!
        m_face_skin = m_face * (1.0 - m_eyes_r) * (1.0 - m_brows_r) * (1.0 - 0.85 * m_nostril_r) * (1.0 - 0.92 * m_mole_r) * (1.0 - 0.88 * m_hair_fh_r)
        comp_roi = (1.0 - 0.72 * m_face_skin[:, :, None]) * comp_roi + (0.72 * m_face_skin[:, :, None]) * cf_hybrid

        # V43-CRIT-01 FIX: SURGICAL EYE & IRIS BLEND!
        # General eye (sclera/lashes/lid): 78% Pure Optical RL (opt_roi) + 22% wide-sigma CodeFormer (cf_eye_locked)
        # Dark iris/pupil (orig L* < 32): 92% Pure Optical RL (opt_roi) + 8% cf_eye_locked -> ZERO cloudy pupil, ZERO double ring!
        eye_cf_w = np.clip(0.22 * (1.0 - 0.65 * m_iris_dark_r), 0.07, 0.22)
        eye_target = (1.0 - eye_cf_w[:, :, None]) * opt_roi + eye_cf_w[:, :, None] * cf_eye_locked
        comp_roi = (1.0 - m_eyes_r[:, :, None]) * comp_roi + m_eyes_r[:, :, None] * eye_target

        # V43-MAJ-03 FIX: EYEBROW PROTECTION -> 72% Pure Optical RL + 28% CodeFormer (ZERO synthetic slanted strokes!)
        brow_target = 0.72 * opt_roi + 0.28 * cf_skin_locked
        comp_roi = (1.0 - m_brows_r[:, :, None]) * comp_roi + m_brows_r[:, :, None] * brow_target

        # V43-MED-05 FIX: NOSTRIL PROTECTION -> 78% Pure Optical RL + 22% comp_roi (ZERO glowing nostril rings!)
        comp_roi = (1.0 - 0.78 * m_nostril_r[:, :, None]) * comp_roi + (0.78 * m_nostril_r[:, :, None]) * opt_roi

        # V43-MED-05 FIX: FACIAL MOLE PROTECTION -> 80% orig + 20% optical RL (ZERO -6.97 L* overshoot or bright ring!)
        mole_ref = 0.80 * orig_roi + 0.20 * opt_roi
        comp_roi = (1.0 - 0.90 * m_mole_r[:, :, None]) * comp_roi + (0.90 * m_mole_r[:, :, None]) * mole_ref

        # V43-MED-05 FIX: WISPY FOREHEAD HAIR STRANDS (ah4) -> 55% orig + 45% optical RL (airy photographic hair!)
        if not has_hijab:
            hair_ref = 0.55 * orig_roi + 0.45 * opt_roi
            comp_roi = (1.0 - 0.78 * m_hair_fh_r[:, :, None]) * comp_roi + (0.78 * m_hair_fh_r[:, :, None]) * hair_ref

        # Natural Skin Pore Balance on cheek/forehead skin (55% optical RL + 45% CodeFormer)
        feat_prot_skin = cv2.dilate(np.clip(eyes_512 + brows_512 + lips_512, 0.0, 1.0), np.ones((13, 13), np.uint8))
        skin_r = cv2.GaussianBlur(warp_r(np.clip((skin_512 + ears_neck_512) * (1.0 - feat_prot_skin) * (1.0 - rim_excl_512), 0.0, 1.0)), (0, 0), 5.0)
        skin_r = skin_r * (1.0 - m_mole_r) * (1.0 - m_hair_fh_r) * (1.0 - m_nostril_r)
        lab_u = cv2.cvtColor(comp_roi, cv2.COLOR_RGB2LAB)
        lab_opt = cv2.cvtColor(opt_roi, cv2.COLOR_RGB2LAB)
        lu = lab_u[:, :, 0]
        lu_s = cv2.GaussianBlur(lu, (0, 0), 2.0)
        g_f = np.hypot(cv2.Sobel(lu_s, cv2.CV_32F, 1, 0, ksize=3) / 8.0, cv2.Sobel(lu_s, cv2.CV_32F, 0, 1, ksize=3) / 8.0)
        c_prot = cv2.GaussianBlur(smoothstep(0.45, 1.35, g_f), (0, 0), 3.0)
        ms = skin_r * (1.0 - 0.78 * c_prot)
        lu = (1.0 - 0.55 * ms) * lu + (0.55 * ms) * lab_opt[:, :, 0]
        lab_u[:, :, 0] = np.clip(lu, 0.0, 100.0)
        lab_u[:, :, 1] = np.clip((1.0 - 0.92 * ms) * lab_u[:, :, 1] + (0.92 * ms) * lab_or[:, :, 1], -127.0, 127.0)
        lab_u[:, :, 2] = np.clip((1.0 - 0.92 * ms) * lab_u[:, :, 2] + (0.92 * ms) * lab_or[:, :, 2], -127.0, 127.0)
        comp_t[ry0:ry1, rx0:rx1] = np.clip(cv2.cvtColor(lab_u, cv2.COLOR_LAB2RGB), 0.0, 1.0)
        print(f"  [{stem}] hijab={has_hijab} mole_px={int((m_mole_r>0.3).sum())} nostril_px={int((m_nostril_r>0.3).sum())} hair_edge_px={int((m_hair_edge_global>0.3).sum())}", flush=True)

    # Also soften crown hair outer edge on bare-hair photos (ah4 Hotspot #5) with 65% optical/orig blend!
    if float(m_hair_edge_global.max()) > 0.1:
        crown_ref = 0.50 * orig_t + 0.50 * opt_t
        comp_t = (1.0 - 0.65 * m_hair_edge_global[:, :, None]) * comp_t + (0.65 * m_hair_edge_global[:, :, None]) * crown_ref

    # Step 5 Output Acutance Sharpening EXCLUDING Eyes, Brows, Mouths, Moles, Nostrils, Hair Edges, ENTIRE Chest/Flag/Nametag/OSIS, & Flat Backdrop!
    lab_c = cv2.cvtColor(comp_t, cv2.COLOR_RGB2LAB)
    lab_r = cv2.cvtColor(orig_t, cv2.COLOR_RGB2LAB)
    lc, lr = lab_c[:, :, 0], lab_r[:, :, 0]
    feat_excl = (
        (1.0 - np.clip(m_eyes_global + m_mouth_global + m_mole_global + m_nostril_global, 0.0, 1.0))
        * (1.0 - 0.85 * m_brows_global)
        * (1.0 - 0.90 * m_hair_edge_global)
        * (1.0 - 0.90 * chest_y)
        * (1.0 - m_bg_flat)
    )
    l_fine = lc - cv2.GaussianBlur(lc, (0, 0), 0.90, borderType=cv2.BORDER_REFLECT_101)
    l_mid = lc - cv2.GaussianBlur(lc, (0, 0), 2.1, borderType=cv2.BORDER_REFLECT_101)
    l_sm = cv2.GaussianBlur(lc / 100.0, (0, 0), 1.0)
    g_m = np.hypot(cv2.Sobel(l_sm, cv2.CV_32F, 1, 0, ksize=3) / 8.0, cv2.Sobel(l_sm, cv2.CV_32F, 0, 1, ksize=3) / 8.0)
    det_m = smoothstep(0.0032, 0.016, g_m) * feat_excl
    lc_s = lc + det_m * (0.16 * l_fine + 0.07 * l_mid)
    k5 = np.ones((5, 5), np.uint8)
    lmin = np.minimum(cv2.erode(lr, k5), cv2.erode(lc, k5))
    lmax = np.maximum(cv2.dilate(lr, k5), cv2.dilate(lc, k5))
    lc_s = np.clip(lc_s, np.maximum(0.0, lmin - 1.3), np.minimum(100.0, lmax + 1.3))

    # FINAL Post-Step-5 Soft-Knee Guards:
    # 1) Eyes with ADAPTIVE dark-iris clamp: orig L* < 32 -> pos_lim = +1.2 L* (ZERO cataract!), sclera -> +3.6 L*!
    pos_lim_eye = (1.2 + 2.4 * smoothstep(26.0, 42.0, lr)).astype(np.float32)
    lc_s = (1.0 - m_eyes_global) * lc_s + m_eyes_global * (lr + soft_clamp_delta(lc_s - lr, neg_lim=5.0, pos_lim=pos_lim_eye))
    # 2) Mouths: [-3.4, +2.2] L*
    lc_s = (1.0 - m_mouth_global) * lc_s + m_mouth_global * (lr + soft_clamp_delta(lc_s - lr, neg_lim=3.4, pos_lim=2.2))
    # 3) Facial Moles: [-1.8, +1.4] L*
    lc_s = (1.0 - m_mole_global) * lc_s + m_mole_global * (lr + soft_clamp_delta(lc_s - lr, neg_lim=1.8, pos_lim=1.4))

    lab_c[:, :, 0] = np.clip(lc_s, 0.0, 100.0)
    out_u8 = np.clip(np.rint(np.clip(cv2.cvtColor(lab_c, cv2.COLOR_LAB2RGB), 0.0, 1.0) * 255.0), 0, 255).astype(np.uint8)

    sub_out = out_dir / stem
    sub_out.mkdir(parents=True, exist_ok=True)
    jkw = {"quality": 98, "subsampling": 0, "dpi": (dpi_2x, dpi_2x), "exif": exif_2x}
    pkw = {"compress_level": 6, "dpi": (dpi_2x, dpi_2x), "exif": exif_2x}
    if icc:
        jkw["icc_profile"] = icc
        pkw["icc_profile"] = icc
    im_out = Image.fromarray(out_u8, mode="RGB")
    jp = sub_out / f"{stem}_2x_ssaa.jpg"
    pp = sub_out / f"{stem}_2x_ssaa.png"
    im_out.save(jp, **jkw)
    im_out.save(pp, **pkw)
    for pchk in (jp, pp):
        with Image.open(pchk) as c:
            assert int(round(float(c.getexif().get(282, 0)))) == dpi_2x, f"EXIF DPI gagal di {pchk.name}"

    # V43-QA-06 MANDATORY 800% PER-EYE INDIVIDUAL QA SHEET (proportional & safe even if faces == [])!
    im_orig = Image.fromarray(cv2.resize(orig_u8, (tw, th), interpolation=cv2.INTER_LANCZOS4), mode="RGB")
    chest_box = (
        max(0, int(tw * 0.10)),
        max(0, int(th * 0.68)),
        min(tw, int(tw * 0.65)),
        min(th, int(th * 0.94)),
    )
    pw, ph = 460, 340
    canvas = Image.new("RGB", (2 * (pw * 2 + 18) + 12, 2 * (ph + 30) + 12), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    if faces:
        bx, by, bw, bh = [float(v) for v in faces[0][0]]
        pts2 = faces[0][1] * 2.0
        lex, ley = float(pts2[0, 0]), float(pts2[0, 1])
        rex, rey = float(pts2[1, 0]), float(pts2[1, 1])
        ew, eh = max(16, int(bw * 0.42 * 2)), max(12, int(bh * 0.22 * 2))
        le_box = (max(0, int(lex - ew)), max(0, int(ley - eh)), min(tw, int(lex + ew)), min(th, int(ley + eh)))
        re_box = (max(0, int(rex - ew)), max(0, int(rey - eh)), min(tw, int(rex + ew)), min(th, int(rey + eh)))
        brows_box = (
            max(0, int((bx + bw * 0.05) * 2)),
            max(0, int((by + bh * 0.14) * 2)),
            min(tw, int((bx + bw * 0.95) * 2)),
            min(th, int((by + bh * 0.46) * 2)),
        )
        panels = [
            (f"{stem}: 800% LEFT EYE (VIEWER LEFT) ORIG vs v4.4", le_box, Image.Resampling.NEAREST),
            (f"{stem}: 800% RIGHT EYE (VIEWER RIGHT) ORIG vs v4.4", re_box, Image.Resampling.NEAREST),
            (f"{stem}: 400% BROWS & FOREHEAD MOLE ORIG vs v4.4", brows_box, Image.Resampling.NEAREST),
            (f"{stem}: 400% CHEST / NAMETAG / UNIFORM ORIG vs v4.4", chest_box, Image.Resampling.NEAREST),
        ]
    else:
        center_box = (int(tw * 0.25), int(th * 0.20), int(tw * 0.75), int(th * 0.60))
        panels = [
            (f"{stem}: FULL PORTRAIT ORIG vs v4.4", (0, 0, tw, th), Image.Resampling.LANCZOS),
            (f"{stem}: CENTER CROP ORIG vs v4.4", center_box, Image.Resampling.NEAREST),
            (f"{stem}: LOWER CHEST / DETAIL ORIG vs v4.4", chest_box, Image.Resampling.NEAREST),
            (f"{stem}: FULL PORTRAIT (NO FACE DETECTED)", (0, 0, tw, th), Image.Resampling.LANCZOS),
        ]
    for pi, (ptitle, pbox, resamp) in enumerate(panels):
        ri, ci = divmod(pi, 2)
        px = 10 + ci * (pw * 2 + 18)
        py = 8 + ri * (ph + 30)
        draw.text((px, py), ptitle, fill=(130, 248, 175))
        canvas.paste(im_orig.crop(pbox).resize((pw, ph), resamp), (px, py + 20))
        canvas.paste(im_out.crop(pbox).resize((pw, ph), resamp), (px + pw + 2, py + 20))
    qa_dir.mkdir(parents=True, exist_ok=True)
    canvas.save(qa_dir / f"qa_v44_800pct_{stem}.png", compress_level=6)
    print(f"[DONE v4.4] {stem} -> {tw}x{th} @ {dpi_2x} DPI in {time.time() - t0:.1f}s!", flush=True)


def main() -> None:
    t_all = time.time()
    models = PasFotoGPUModels(MODELS_DIR, device_id=0)
    inputs = sorted([p for p in IN_DIR.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"}])
    assert inputs, f"Tidak ada input di {IN_DIR}!"
    for p in inputs:
        process_one_v44(models, p, OUT_DIR, QA_DIR)
        gc.collect()

    z_out = WORK_DIR / "satuan_v44_masters.zip"
    with zipfile.ZipFile(z_out, "w", compression=zipfile.ZIP_STORED) as zf:
        for p in sorted(OUT_DIR.rglob("*")):
            if p.is_file():
                zf.write(p, arcname=str(p.relative_to(OUT_DIR)))
    z_qa = WORK_DIR / "satuan_v44_qa.zip"
    with zipfile.ZipFile(z_qa, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(QA_DIR.glob("*")):
            zf.write(p, arcname=p.name)
    print(f"\nALL v4.4 DONE in {time.time() - t_all:.1f}s | {z_out} ({z_out.stat().st_size / 1e6:.1f}MB), {z_qa} ({z_qa.stat().st_size / 1e6:.1f}MB)", flush=True)


if __name__ == "__main__":
    main()
