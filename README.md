# Studio Master v4.4 — Restorasi & Upscaling Pas Foto (2× SSAA GPU)

Engine produksi studio profesional **Studio Master v4.4** untuk restorasi, penajaman, dan upscaling pas foto **`2× SSAA`** (`JPG Q98 4:4:4` + `PNG`, EXIF & DPI cetak sinkron, ICC profile utuh) yang berjalan di **Google Colab / Kaggle GPU (CUDA)**.

Versi ini adalah mesin persis yang digunakan untuk menghasilkan master pas foto `ah2_2x_ssaa.jpg` (dan batch `ah1`–`ah4`) dengan lulus audit ketat **zoom 800% per mata terpisah**.

---

## Struktur Folder

```text
porto/
├── README.md                          # Panduan singkat & cara menjalankan
├── STUDIO_QUALITY_STANDARD.md         # SOP kualitas permanen Studio Master v4.4
├── .gitignore                         # Proteksi .secret/, .venv/, .models/, & foto klien
├── 01_input/                          # Taruh foto asli mentah di sini
├── 02_selesai/                        # Hasil akhir siap cetak (2× SSAA JPG & PNG)
├── 03_audit_qc/                       # Lembar audit visual zoom 800% per mata
└── studio/
    └── studio_pasfoto_v44_colab.py    # Engine utama Studio Master v4.4 (CUDA GPU)
```

---

## Fitur Inti Studio Master v4.4

1. **Full 23-Block `RealESRGAN_x4plus` (`1× → 4× → 2× SSAA`)** + Hanning-windowed `phaseCorrelate` subpixel alignment & Lab frequency lock (`96%` chroma preserve).
2. **Dual-Weight `CodeFormer` (`0.82` + `0.90`) + `TV-L1` Optical Flow** dengan proteksi semantik **BiSeNet ResNet-34**.
3. **Proteksi Mata & Iris Ketat (`iris_dark_bright_p99 ≤ +1.5 L*`)**:
   - Lab lock terpisah `low_sigma=28.0` pada zona mata (bebas cincin sabit ganda / halo iris).
   - Piksel iris/pupil gelap (`orig L* < 32`) dilindungi hingga **92% Pure Optical RL** + clamp adaptif pasca-Step 5 (`pos_lim ≤ +1.2 L*`).
4. **Alis, Lubang Hidung, Tahi Lalat, & Rambut Asli**:
   - Alis `72%` Pure Optical RL (bebas guratan sintetis).
   - Lubang hidung `78%` Pure Optical RL, tahi lalat wajah otomatis (`80% orig + 20% optical RL`, soft-knee `[-1.8, +1.4] L*`), serta proteksi helai rambut dahi/puncak.
5. **Proteksi Area Dada / Bendera / Nametag / OSIS**:
   - Zona dada (`y > 60%`) dibatasi `w_esr ≤ 0.24` (`76%+` Pure Optical RL) dan dieksklusi `90%` dari Step 5 acutance — nol garis palsu pada kain putih bendera & bordir huruf tetap organik.
6. **Prepress Sinkron & Lembar QA Otomatis Zoom 800%**:
   - Menyimpan `JPG (Q=98, 4:4:4)` + `PNG` dengan `EXIF IFD0 (256/257/274/282/283/296)` + `SubIFD (40962/40963)` & ICC profile utuh, serta lembar QA otomatis `qa_v44_800pct_<nama>.png` (800% mata kiri, 800% mata kanan, 400% alis/tahi lalat, 400% dada/nametag).

---

## Cara Pakai di Google Colab GPU (Tesla T4)

```bash
# 1. Buat sesi GPU T4 lewat Google Colab CLI
colab new -s studio-v44 --gpu T4

# 2. Kemas foto dari 01_input/ menjadi zip lalu unggah ke /content/input_v44.zip
zip -j /tmp/input_v44.zip 01_input/*.jpg 01_input/*.jpeg 01_input/*.png
colab upload -s studio-v44 /tmp/input_v44.zip /content/input_v44.zip

# 3. Jalankan Studio Master v4.4 di GPU T4 (model ONNX terunduh otomatis)
colab exec -s studio-v44 --timeout 600 -f studio/studio_pasfoto_v44_colab.py

# 4. Unduh hasil master & lembar QA 800%, lalu segera hentikan VM GPU
colab download -s studio-v44 /content/v44_work/satuan_v44_masters.zip ./satuan_v44_masters.zip
colab download -s studio-v44 /content/v44_work/satuan_v44_qa.zip ./satuan_v44_qa.zip
colab stop -s studio-v44
```
