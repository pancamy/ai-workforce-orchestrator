# Skema fine-tuning model untuk Ollama

Pipeline ini bersifat **manual**: contoh tugas yang lolos review dan QA → ekspor dataset →
LoRA MLX → fusion → evaluasi model dasar dan kandidat → promosi dengan konfirmasi ke Ollama.
Tidak ada training, promosi, atau perubahan model aktif secara otomatis. Training tidak dijalankan
di sandbox dan dapat membutuhkan RAM, ruang disk, waktu, dan koneksi unduh yang besar.

## Prasyarat

- Apple Silicon dan macOS, virtual environment proyek, Ollama terpasang dan server berjalan.
- PostgreSQL dan `project_path` Git repository sudah dikonfigurasi seperti di panduan instalasi.
- Instal dependensi training ke environment proyek: `python -m pip install -e '.[training]'`.
  Extra ini hanya memasang MLX-LM di macOS arm64; training tidak didukung pada platform lain.
- `--base-model` harus berupa ID Hugging Face atau direktori model lokal yang dapat dibaca MLX-LM,
  misalnya `mlx-community/Qwen2.5-Coder-3B-Instruct-4bit`. Nama model Ollama seperti
  `qwen2.5-coder:3b` bukan ID model MLX. Unduhan, lisensi dan kompatibilitas model menjadi
  tanggung jawab pengguna. Import Ollama atas fused safetensors bergantung pada arsitektur dan
  versi Ollama; tidak semua model MLX dapat diimpor.
- Pastikan data tidak mengandung rahasia, data pribadi, atau kode yang tidak boleh dipakai melatih
  model. Dataset dan bobot kandidat disimpan di direktori lokal privat project.

## Dataset

Jalankan `workforce model-training status`, lalu `workforce model-training export` setelah minimal
20 contoh terverifikasi tersedia. Batas bisa diubah dengan `--min-examples`, tetapi minimal 5 contoh
tetap diperlukan. Ekspor membagi data 80/20 menjadi `train.jsonl` dan `valid.jsonl` di
`.workforce/training/`. File ini ditimpa pada ekspor berikutnya; snapshot setiap kandidat tidak.
Jumlah contoh kecil hanya cocok untuk eksperimen, bukan ukuran kualitas yang andal.

Alternatifnya, sediakan direktori sendiri menggunakan `--dataset`. Wajib ada `train.jsonl` dan
`valid.jsonl`, dan opsional `test.jsonl`. Satu baris JSON per contoh, contohnya:

```json
{"messages":[{"role":"user","content":"Tuliskan fungsi penjumlahan."},{"role":"assistant","content":"def tambah(a, b):\n    return a + b"}]}
```

Pesan terakhir harus dari assistant; train dan valid masing-masing harus memiliki setidaknya
`--batch-size` baris. Untuk evaluasi yang lebih bermakna, pisahkan `test.jsonl` dari train dan valid
tanpa duplikasi atau kebocoran data. Jika test tidak disediakan, valid disalin ke test untuk
evaluasi: hasilnya **bukan** pengukuran pada data uji independen. Pipeline tidak memeriksa duplikasi.

## Tahapan

1. `workforce model-training train --base-model mlx-community/Qwen2.5-Coder-3B-Instruct-4bit`
   melatih LoRA dan membuat fused safetensors. Pilihan: `--dataset`, `--candidate-name`, `--iters`,
   `--batch-size`, dan `--num-layers`. Simpan UUID kandidat dari output. Default nama kandidat unik;
   nama eksplisit dapat menimpa model Ollama yang sudah ada saat promosi.
2. `workforce model-training evaluate --candidate-id UUID` mengukur loss pada seluruh test snapshot
   untuk model dasar dan model dengan adapter. Default lulus jika loss kandidat tidak lebih tinggi
   dari baseline. `--max-loss-increase` menentukan toleransi kenaikan **absolut**, bukan persentase.
   Evaluasi yang gagal atau error tidak dapat dipromosikan. Lolos loss saja tidak menjamin kualitas,
   keamanan, kualitas kode, atau kompatibilitas dengan Ollama; lakukan review dan pengujian manual.
3. `workforce model-training promote --candidate-id UUID` meminta konfirmasi dan menjalankan
   `ollama create`. Perintah ini dapat mengganti model dengan nama yang sama. Setelah sukses, uji
   kandidat secara manual menggunakan `ollama run NAMA_KANDIDAT`. Model Workforce yang aktif tetap
   tidak berubah; jika hasil memuaskan, pilih secara eksplisit dengan
   `workforce config set ollama_model NAMA_KANDIDAT`.

`workforce model-training status` menampilkan UUID dan status kandidat. Setiap kandidat berisi
snapshot train/valid/test, adapter, fused model, Modelfile, dan metadata loss. Hash dataset diperiksa
sebelum evaluasi dan promosi; ini bukan mekanisme perlindungan terhadap modifikasi oleh pemilik lokal.
Training dan fusion masing-masing dibatasi 1 jam, evaluasi tiap model dan promosi 30 menit. Jika gagal,
direktori kandidat parsial dapat tertinggal dan dapat diperiksa atau dihapus secara manual. Fusion
dequantized membutuhkan ruang lebih besar daripada model 4-bit; sediakan ruang disk yang cukup.

## Rujukan

- [MLX-LM](https://github.com/ml-explore/mlx-lm)
- [Ollama: importing a model](https://docs.ollama.com/import)