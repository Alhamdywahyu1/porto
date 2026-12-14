# Standar Utama Kualitas Restorasi Foto Studio (SOP v4.4 — Permanen)

Dokumen ini adalah **Standar Utama Permanen (Studio Master v4.4)** untuk seluruh pengerjaan restorasi, penajaman, dan *upscaling* pas foto `2× SSAA` menggunakan engine [studio_pasfoto_v44_colab.py](studio/studio_pasfoto_v44_colab.py).

---

## 1. Prinsip Mutlak
1. **Identitas & Struktur Wajah 100% Asli:** Bentuk rahang, pipi, hidung, kelopak mata, alis, bibir, tahi lalat, dan pencahayaan asli terkunci ketat pada foto input.
2. **Iris & Pupil Hitam Pekat Alami (Zero Cloudy / Double-Ring):** Tidak boleh ada kabut abu-abu katarak maupun cincin sabit ganda di tepi iris (`iris_dark_bright_p99 ≤ +1.5 L*` untuk seluruh piksel mata `orig L* < 32`).
3. **Alis & Rambut Organik:** Arah dan kerapatan rambut alis serta helai rambut tipis dahi/puncak kepala harus berasal dari optik asli (bebas guratan sintetis AI).
4. **Seragam, Bendera, Nametag, & OSIS Tanpa Halusinasi:** Kain bendera bebas garis diagonal palsu dan bordir nametag/emblem OSIS tajam organik tanpa *ink-bleed* bergerigi.
5. **Prepress Siap Cetak 1:1:** Setiap output (`JPG Q98 4:4:4` dan `PNG`) wajib menyimpan `DPI` proporsional (`in_dpi × 2`), `EXIF IFD0` (`256/257/274/282/283/296`), `SubIFD` (`40962/40963`), serta `ICC profile` utuh.

---

## 2. Arsitektur Pipeline Studio Master v4.4

| Tahap | Spesifikasi Wajib (v4.4) | Tujuan |
| :--- | :--- | :--- |
| **1. Optical Base (`1×`)** | Richardson-Lucy Optical Deconvolution (`radius=1.12, iter=12, damping=0.0022, usm=0.24`) dengan batas anti-ringing lokal `[-1.3, +2.0] L*`. | Dasar ketajaman optik murni untuk iris, alis, lubang hidung, tahi lalat, bendera, dan bordir nametag. |
| **2. Super-Resolution (`4× → 2× SSAA`)** | **`realesrgan_x4plus.onnx` (23-block RRDBNet penuh)** `tile=256, pad=16` → `GaussianBlur(0.45)` → `INTER_AREA` `2× SSAA` → Hanning `phaseCorrelate` alignment. | Ketajaman kontur kain, hijab, dan latar tanpa *aliasing* maupun geser subpiksel. |
| **3. Blending Adaptif & Proteksi Dada** | Area umum `w_esr = 0.48 - 0.14·tex_damp`; area dada/seragam (`y > 60%`) dibatasi `w_esr ≤ 0.24` (`76%+` Optical RL); latar polos `85%` foto asli; Lab frequency lock `low_sigma=18.0` (`96%` chroma). | Menghilangkan 100% halusinasi garis pada kain bendera & mencegah bordir nametag/OSIS bergerigi. |
| **4. Wajah (`CodeFormer + BiSeNet + TV-L1`)** | YuNet 5-landmark → Dual-Weight `CodeFormer` (`50% w=0.82 + 50% w=0.90`) → `skimage.registration.optical_flow_tvl1` (`max_disp=1.5 px`). | Restorasi kulit & kontur wajah presisi tanpa pergeseran geometri. |
| **5. Proteksi Semantik Fitur Kritis** | - **Mata & Iris**: Lab lock terpisah `low_sigma=28.0`; `CodeFormer ≤ 22%` (dan **`≤ 8%` pada iris gelap `orig L* < 32`** → `92%` Pure Optical RL).<br>- **Alis (`brows_512`)**: `72%` Pure Optical RL + `28%` CodeFormer.<br>- **Lubang Hidung**: `78%` Pure Optical RL.<br>- **Tahi Lalat Wajah**: `90%` eksklusi CodeFormer (`80% orig + 20% opt`).<br>- **Rambut Dahi/Puncak (non-hijab)**: tanpa `erode(hair_512)`, `55% orig + 45% opt`.<br>- **Pori Kulit**: `55%` Optical RL + `92%` chroma asli. | Menjamin mata jernih natural, alis asli, tahi lalat utuh, rambut bebas halo, dan pori kulit nyata. |
| **6. Step 5 Acutance & Soft-Knee Clamp** | Acutance halus (`0.16·fine + 0.07·mid`, clamp `±1.3 L*`) dengan eksklusi mata, bibir, tahi lalat, lubang hidung, `85%` alis, `90%` tepi rambut, `90%` zona dada, & latar. Diikuti soft-knee final: **iris gelap `pos_lim = +1.2 L*`** (sklera `+3.6 L*`), bibir `[-3.4, +2.2] L*`, tahi lalat `[-1.8, +1.4] L*`. | Ketajaman akhir bersih tanpa halo, tanpa *cataract iris*, dan tanpa overshoot tahi lalat/bordir. |

---

## 3. Gerbang Audit Visual Wajib (800% Per-Mata)
Setiap eksekusi otomatis menghasilkan lembar QA `qa_v44_800pct_<nama>.png` yang wajib diperiksa secara visual:
1. **Zoom 800% Mata Kiri & Mata Kanan (terpisah):** Iris hitam pekat natural, `iris_dark_bright_p99 ≤ +1.5 L*`, nol cincin ganda.
2. **Zoom 400% Alis & Tahi Lalat:** Helai alis organik dan tahi lalat tidak menghitam berlebihan atau memudar.
3. **Zoom 400% Area Dada (Nametag / Bendera / OSIS / Rambut):** Huruf bordir terbaca tegas tanpa gerigi, kain bendera bersih tanpa pola garis palsu.
4. **Verifikasi Metadata:** `EXIF IFD0 + SubIFD`, `DPI` cetak sinkron, `ICC profile` utuh, dan `PSNR JPG vs PNG > 50 dB`.
