# Panduan penggunaan Local AI Workforce

## 1. Status aplikasi saat ini

Local AI Workforce adalah preview terminal untuk mengatur agen AI lokal menggunakan Ollama. Setelah Docker sandbox dan izin dikonfigurasi, `workforce run` dapat bekerja pada repository disposable. Uji live kalkulator berhasil sekali; ini belum audit keamanan independen atau jaminan semua task.

`workforce run` memerlukan Docker Desktop, `sandbox_image` lokal yang dipin digest, repository Git yang dikonfigurasi, dan izin yang sesuai. Tanpa prasyarat itu, proses gagal tertutup. Task disalin ke snapshot private; source `.git` tidak dipasang ke container. Gunakan hanya repo disposable sampai ada review keamanan independen.

Jangan hubungkan StockMindAI, repository produksi, atau repository yang berisi data sensitif. Jangan mengubah atau melewati gate keamanan. Lihat [batas keamanan](../reference/security.md) dan [laporan acceptance](../reports/final-acceptance-report.md).

## 2. Persyaratan

- macOS, Python 3.11 atau lebih baru, dan Git.
- Docker Desktop berjalan secara lokal.
- Ollama yang berjalan secara lokal.
- Model lokal yang tepercaya dan sesuai kapasitas memori, misalnya `qwen2.5-coder:3b` untuk awal. Kebutuhan memori sebenarnya bergantung pada model dan kondisi mesin.
- Terminal dan akses internet saat menginstal dependensi serta mengunduh model. Setelah model dan dependensi tersedia, aplikasi tidak memerlukan layanan AI cloud wajib.

Endpoint loopback saja tidak menjamin privasi: server dan model yang digunakan tetap harus tepercaya. Perlu pembatasan jaringan tersendiri untuk memastikan data tidak dikirim keluar.

## 3. Instalasi pertama

Buka Terminal, masuk ke direktori proyek Workforce ini, lalu jalankan:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Instal Ollama melalui distribusi resmi macOS dan jalankan aplikasinya. Setelah layanan Ollama aktif, unduh model lokal:

```sh
ollama pull qwen2.5-coder:3b
ollama list
```

Perintah `pull` mengunduh model melalui jaringan. Jika memilih model lain, gunakan nama yang benar-benar tercantum pada `ollama list`.

Bangun runtime sandbox (build perlu akses registry; runtime container tanpa jaringan):

```sh
docker build --pull=false -f docker/sandbox.Dockerfile \
	-t local-ai-workforce-sandbox:py312-pytest835-git docker
docker image inspect local-ai-workforce-sandbox:py312-pytest835-git --format '{{.Id}}'
```

## 4. Memulai aplikasi

Untuk terminal baru, masuk lagi ke direktori proyek Workforce dan aktifkan virtual environment:

```sh
source .venv/bin/activate
workforce start
workforce health
```

`start` menyiapkan state dan memeriksa Ollama serta runtime sandbox (Python, Git, pytest). `health` juga menampilkan resource dan concurrency. Keduanya tidak membuktikan keamanan menyeluruh atau bahwa semua task akan berhasil.

Jika perintah `workforce` tidak ditemukan atau executable virtual environment lama tidak dapat dijalankan, pastikan environment aktif dan ulangi instalasi editable pada langkah 3. Lihat juga [troubleshooting](troubleshooting.md).

## 5. Konfigurasi sandbox dan repository percobaan

Salin image ID dari output `docker image inspect` lalu konfigurasikan. Buat repository Git disposable untuk latihan; jangan gunakan StockMindAI.

```sh
workforce config set sandbox_image sha256:ISI_DENGAN_IMAGE_ID_64_HEX
workforce config set project_path /absolute/path/to/disposable-git-repo
workforce config set allow_write true
workforce config set allow_git true
workforce config set allow_tests true
workforce config
workforce health
```

Ganti placeholder dengan nilai sebenarnya. Izin write/Git/test default-nya mati; perintah di atas adalah izin eksplisit untuk repo uji saja. Untuk detail pemisahan container dan batasnya, lihat [panduan sandbox](sandbox-eksperimental.md).

## 6. Perintah yang tersedia

| Perintah | Kegunaan dan batas saat ini |
| --- | --- |
| `workforce start` | Memeriksa Ollama dan runtime sandbox yang dikonfigurasi. |
| `workforce health` | Memeriksa model, image sandbox, database, hardware, dan concurrency. |
| `workforce sandbox-check IMAGE` | Probe sintetis untuk image Docker; tidak menyimpan `sandbox_image`. |
| `workforce status` | Menampilkan project yang dikonfigurasi, run aktif atau terakhir, dan jumlah task/approval. |
| `workforce employees` | Menampilkan identitas, peran, dan tool yang diizinkan. |
| `workforce tasks` | Menampilkan task yang tersimpan dan ID lengkapnya. |
| `workforce report` | Menampilkan hingga 50 event terbaru, bukan keseluruhan laporan run tersimpan. |
| `workforce config` | Menampilkan konfigurasi efektif. |
| `workforce config set KEY VALUE` | Memvalidasi dan menyimpan pengaturan. |
| `workforce run "deskripsi"` | Membuat snapshot private dan menjalankan workflow melalui container jika preflight/izin lolos; checkout sumber tidak diubah. |
| `workforce run "deskripsi" --direct-worktree` | Opt-in per run: membuat linked worktree branch `workforce/<UUID>` di repository; Git, pytest, dan perintah argv berjalan di host. Wajib mengaktifkan write/Git/test. Perubahan lokal checkout aktif tetap utuh tetapi tidak ikut ke branch baru. Mode ini memakai satu task implementasi dan timeout operasi default 600 detik (`--direct-timeout`, maksimum 900); QA bisa dibatasi dengan `--direct-test-target tests/test_file.py`. Kode proyek berjalan dengan hak user, tanpa Docker sandbox; gunakan hanya repo yang dipercaya. |
| `workforce run "deskripsi" --direct-checkout` | Mode tanpa worktree: bekerja pada checkout/branch aktif. Branch `workforce/<UUID>` dengan `git checkout -b` hanya dibuat jika prompt tugas secara eksplisit meminta branch baru. Data, database, artifacts, backups, logs, output dan file sensitif dikecualikan dari staging otomatis. Proses host tetap mendapat hak user penuh; hanya untuk repo yang dipercaya. |
| `workforce checkpoints` | Menampilkan checkpoint privat repository dari PostgreSQL di Docker. |
| `workforce run "lanjutan" --direct-checkout --resume-checkpoint ID` | Melanjutkan dengan konteks checkpoint pada branch aktif yang cocok. Isi checkpoint dianggap konteks historis tidak tepercaya, bukan instruksi baru. |
| `workforce run --publish-branch "deskripsi"` | Opt-in: setelah semua task lolos QA dan review, buat branch lokal pada repository sumber. Tidak checkout, merge, atau push. Menolak working tree tracked yang kotor, konflik file untracked, path sensitif, dan perubahan HEAD selama run. |
| `workforce stop` | Meminta pembatalan kooperatif; tidak langsung menghentikan panggilan yang sedang berlangsung. |
| `workforce recover RUN_ID` | Dengan konfirmasi, menandai run aktif sebagai abandoned; tidak melanjutkan atau membatalkan prosesnya. |
| `workforce approve TASK_ID` | Mencatat penerimaan verifikasi QA manual yang sedang menunggu; bukan kelulusan QA otomatis dan tidak melakukan merge. |
| `workforce reject TASK_ID` | Menolak approval yang sedang menunggu untuk task tersebut. |

Contoh pemeriksaan:

```sh
workforce --help
workforce employees
workforce status
workforce tasks
workforce report
workforce config
```

## 6. Mengatur model dan budget

Misalnya gunakan model default lokal, tanpa batas langkah **per agen**, dengan budget workflow yang tetap aktif:

```sh
workforce config set ollama_model qwen2.5-coder:3b
workforce config set ollama_base_url http://127.0.0.1:11434
workforce config set max_agent_steps 0
workforce config set workflow_max_model_calls 32
workforce config set workflow_max_requested_tokens 262144
workforce config
```

`max_agent_steps=0` menghapus batas langkah per agen, **bukan** semua batas workflow. Panggilan Director, agen, dan reviewer berbagi `workflow_max_model_calls` dan `workflow_max_requested_tokens`. Budget token ini menghitung kapasitas yang diminta, bukan token aktual. Jika tugas kelak membutuhkan lebih banyak panggilan, kedua budget dapat dinaikkan secara hati-hati; itu tidak menjamin agen akan selesai atau mencegah pengulangan tool.

CLI membaca `~/.config/local-ai-workforce/config.toml`, lalu nilai `WORKFORCE_*` dari `.env` di folder aplikasi Workforce, lalu environment shell (prioritas tertinggi). Salin [.env.example](../../.env.example) menjadi `.env`, jalankan `docker compose up -d postgres`, lalu isi `WORKFORCE_PROJECT_PATH=/path/absolut/repo`. PostgreSQL berjalan pada `127.0.0.1:54329` dan datanya disimpan dalam Docker volume. File `.env` diabaikan Git; jangan commit atau masukkan kredensial ke `.env.example`. `workforce config` menyamarkan password database. `config set` menyimpan nilai efektif kecuali URL database yang berisi kredensial. Untuk penjelasan setiap parameter, lihat [konfigurasi model](model-configuration.md).

Model memakai endpoint HTTP(S) loopback saja. PostgreSQL menjadi database utama di Docker; volume dikelola Compose. SQLite lama di `~/.local/state/local-ai-workforce/workforce.sqlite3` akan diimpor sekali pada koneksi pertama dan dibiarkan sebagai backup. Lindungi database dan backup karena dapat berisi deskripsi tugas, path, pesan, kode dan output.

## 7. Memberikan task

Dengan repository disposable yang sudah dikonfigurasi, berikan task dengan tujuan, kriteria tes, dan batas perubahan yang spesifik. Contoh:

```sh
workforce run "Perbaiki bug fungsi add agar menjumlahkan dua input, jalankan tes yang tersedia, lalu laporkan perubahan dan bukti QA. Jangan ubah file lain."
workforce tasks
workforce status
workforce report
```

Selama `workforce run` berlangsung, terminal menampilkan rencana Director, role yang menerima tiap task, langkah/tool agen, diff perubahan, hasil QA, temuan review, revisi, commit, dan status akhir. Isi file yang dibaca tidak dicetak; diff dan output tes ditampilkan agar perubahan dan bukti dapat diperiksa. Karena diff/output dapat memuat informasi dari repository, gunakan hanya repository disposable.

Untuk meminta Workforce bekerja pada linked worktree langsung di repository yang dikonfigurasi, tambahkan `--direct-worktree`. Checkout dan perubahan lokal yang sedang aktif tidak disentuh; branch/ref baru dibuat dari HEAD yang tercatat saat preflight, jadi perubahan lokal tidak ikut. Mode ini menggabungkan rencana menjadi satu task implementasi agar QA repo tidak dijalankan berulang untuk setiap subtask. `--direct-timeout` mengatur batas tiap operasi host; `--direct-test-target tests/test_file.py` membatasi QA otomatis pada file/direktori tes tertentu. Git, pytest, dan perintah argv berjalan pada host; kode mendapat hak akun macOS dan tidak dibatasi Docker. Tidak ada interpretasi shell, namun argv tetap bisa menjalankan program dengan hak penuh user. Hanya gunakan pada source yang kamu percaya. Opsi ini tidak dapat digabung dengan `--publish-branch`.

Jika kamu ingin Workforce memakai checkout yang sudah dikonfigurasi tanpa linked worktree, gunakan `--direct-checkout`. Secara default Workforce tetap pada branch aktif; `git checkout -b workforce/<UUID>` hanya dijalankan jika prompt secara eksplisit meminta branch baru. Perubahan lokal yang sudah ada tetap berada di working tree tetapi data/database/artifacts/output dan file sensitif difilter dari staging Workforce. Periksa `git status` dan diff sebelum memakai hasilnya.

Sebelum planning setiap perintah `workforce run`, Workforce membaca checkpoint terbaru untuk repository tujuan dari PostgreSQL. Setelah run yang memiliki task terencana, checkpoint baru disimpan ke database beserta output workflow yang dibatasi ukurannya. File checkpoint lama dari `.workforce/checkpoints` atau `.git/workforce-checkpoints` dimigrasikan ke database dan dihapus. Data proyek terpisah berdasarkan root repository. Daftar dengan `workforce checkpoints`; lanjutkan secara eksplisit pada branch aktif yang sama dengan `workforce run --direct-checkout --resume-checkpoint CHECKPOINT_ID "instruksi lanjutan"`.

Contoh perubahan kode hanya masuk korpus fine-tuning jika review, QA, dan commit berhasil. `workforce model-training status` menampilkan jumlah contoh terverifikasi; `workforce model-training export` menyiapkan file train/validation JSONL secara manual jika jumlah minimum tercapai. Export belum melatih atau mengaktifkan model Ollama; trainer kompatibel harus dijalankan dan kandidat dievaluasi secara terpisah.

Review dan QA dijalankan oleh workflow; commit dibuat di branch `workforce/<UUID>` dalam snapshot private. Tanpa `--publish-branch`, source checkout dan refs Git sumber tidak berubah. Dengan flag itu, hanya dibuat satu branch lokal berdasarkan source HEAD yang diverifikasi; working tree sumber tidak di-checkout atau diubah, dan tidak ada merge/push otomatis. Branch tersebut memuat patch final setelah semua task selesai sukses, QA lulus, dan review menyetujui. Periksa branch dan perubahan sebelum tindakan manual. Fitur ini belum diaudit independen; jangan gunakan pada repo sensitif/produksi sampai ada review keamanan.

## 8. Menghentikan dan memulihkan run

Jika ada run aktif, jalankan pada terminal lain dengan konfigurasi dan database yang sama:

```sh
workforce stop
workforce status
```

`stop` hanya mencatat permintaan pembatalan. Panggilan model atau operasi blocking yang sudah berjalan tidak langsung dihentikan. Status pembatalan baru berlaku setelah workflow mengakuinya.

Jika proses crash dan run tetap aktif, lihat ID lengkap pada `workforce status`. **Pastikan sendiri proses pemilik dan semua proses turunannya sudah berhenti** sebelum menggunakan `workforce recover RUN_ID`, dengan `RUN_ID` diganti ID sebenarnya. Konfirmasikan prompt hanya setelah pemeriksaan tersebut. Recovery menandai run sebagai abandoned dan melepas lock; ia tidak menghentikan proses, memulihkan file, atau melanjutkan task.

## 9. Approval dan penolakan

Gunakan ID lengkap dari `workforce tasks`. Approval hanya dapat diproses ketika tidak ada workflow aktif dan task memiliki approval yang masih pending.

```sh
workforce approve TASK_ID
workforce reject TASK_ID
```

Ganti `TASK_ID` dengan ID sebenarnya dan pilih salah satu keputusan, bukan keduanya. `approve` saat ini hanya menerima permintaan `manual_qa_verification`; task ditandai `failed` karena QA otomatis tetap belum diverifikasi. `reject` menandai task sebagai `rejected`. Tidak ada perintah ini yang menjalankan QA, mengizinkan operasi produksi, melanjutkan workflow, atau merge branch.

## 10. Menjalankan pengujian platform

Dari direktori proyek Workforce dengan environment aktif:

```sh
python -m pytest -q
python -m ruff check src/workforce tests
```

Tes live acceptance memerlukan Ollama, Docker sandbox image, dan model lokal:

```sh
WORKFORCE_LIVE_TEST=1 WORKFORCE_SANDBOX_IMAGE='sha256:IMAGE_ID' \
	python -m pytest -q -s tests/test_phase2_live.py::test_live_workforce_repairs_disposable_bug_inside_sandbox
```

Tes live dapat gagal karena perilaku model. Beberapa tes offline memakai backend mock dan **bukan** bukti keamanan sandbox. Lihat [laporan acceptance](../reports/final-acceptance-report.md) untuk hasil dan batasan keamanan.