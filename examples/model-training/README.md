# Contoh dataset model training

Dataset sintetis ini hanya untuk mencoba format dan pipeline, **bukan** contoh yang dikumpulkan
dari tugas Workforce atau diverifikasi melalui review dan QA. Enam contoh train, dua validasi,
dan dua test terlalu sedikit untuk menghasilkan model atau penilaian kualitas yang andal.
Contohnya merupakan tugas pemrograman sederhana, bukan dataset prediksi saham.

Setiap baris berisi satu objek JSON dengan `messages`: instruksi pengguna dan jawaban berupa diff.
Pisahan test berbeda dari data train dan validasi, tetapi tugas-tugasnya mirip dan tidak membuktikan
kemampuan generalisasi. Untuk penggunaan nyata, gunakan dataset yang lebih besar, representatif,
berlisensi sesuai, bebas rahasia, dan memiliki test yang benar-benar independen.

Dari direktori root proyek, dataset dapat dipilih dengan opsi `--dataset examples/model-training`
pada `workforce model-training train`. Perintah ini tetap melatih model sungguhan dan membutuhkan
resource, unduhan model, serta layanan yang dijelaskan dalam [panduan training](../../docs/guides/MODEL_TRAINING.md).