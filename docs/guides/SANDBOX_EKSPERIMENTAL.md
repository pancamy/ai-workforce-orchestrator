# Docker sandbox Workforce

## Status

Backend Docker kini terhubung ke `workforce run`. Uji acceptance live berhasil pada repository kalkulator disposable: model lokal memperbaiki bug `add`, review menyetujui diff, pytest melaporkan tes lulus, dan commit berada pada branch `workforce/<UUID>` dalam snapshot private. Checkout source asli tidak berubah. Tes CLI live juga berhasil.

**Ini tetap preview eksperimental, bukan validasi keamanan independen atau persetujuan memakai StockMindAI.** Jangan gunakan pada repository produksi/sensitif. Perlindungan bergantung pada Docker Desktop/VM, host, image tepercaya, konfigurasi, dan batasan backend.

## Membuat image runtime lokal

Gunakan Docker Desktop yang berjalan. Dockerfile menggunakan base Python yang dipin digest, lalu memasang Git dan pytest **saat build**. Runtime container menggunakan jaringan `none`; tidak ada instalasi dependency saat runtime. Tinjau Dockerfile dan asal image sebelum membangun.

1. Dari root Workforce, bangun image dengan tag lokal:

	```sh
	docker build --pull=false -f docker/sandbox.Dockerfile \
	  -t local-ai-workforce-sandbox:py312-pytest835-git docker
	```

	Build memerlukan akses registry untuk base image dan package OS/Python. Versi base dipin, tetapi repository apt berisi versi paket saat build; untuk reproducibility ketat pin pula versi paket atau gunakan image yang direview dan didistribusikan secara internal.
2. Ambil image ID immutable lokal:

	```sh
	docker image inspect local-ai-workforce-sandbox:py312-pytest835-git --format '{{.Id}}'
	```

3. Simpan nilai ID itu sebagai konfigurasi Workforce (jangan tulis tanda `<...>`):

	```sh
	workforce config set sandbox_image sha256:ISI_DENGAN_IMAGE_ID_64_HEX
	workforce start
	workforce health
	```

	Image ID tidak dikirim ke registry dan `--pull=never` mencegah runtime pull. `start`, `health`, dan workflow memeriksa image/runtime. Konfigurasi `project_path` serta `allow_write`, `allow_git`, `allow_tests` tetap harus dipilih eksplisit. Jangan arahkan ke StockMindAI.

## Dynamic analysis: sandbox atau host

Pilihan yang direkomendasikan tetap:

```sh
workforce run "Pelajari arsitektur proyek" --sandbox --dynamic-analysis
```

Untuk repository yang **sepenuhnya dipercaya**, host langsung juga tersedia:

```sh
workforce run "Pelajari arsitektur proyek" --direct-checkout --dynamic-analysis
```

Host mode memerlukan `allow_tests=true`. Tepat sebelum probe, Workforce menampilkan peringatan dan meminta konfirmasi interaktif `y/n`; jawaban `n` atau sesi tanpa terminal interaktif tidak menjalankan tes. Jawaban `y` mengizinkan profile test tetap berjalan dengan akun pengguna dan environment terminal saat ini, tanpa shell buatan model. **Ini bukan sandbox**: kode tes dapat menulis file, membaca credential yang dapat diakses akun, memakai jaringan, atau membuat proses. Workforce melaporkan perubahan status Git yang terdeteksi, tetapi tidak mengembalikan atau menghapus perubahan host. Jangan gunakan pada repository tidak dipercaya, sensitif, atau produksi.

Profile yang dideteksi meliputi Python, Node, Go, Rust, Maven, Gradle, .NET, PHP, Ruby, dan CMake. Maksimal empat profile dijalankan per invocation; profile lain dilaporkan sebagai deferred. Sandbox mode tetap menggunakan salinan sementara tanpa jaringan. Host mode menguji working tree langsung dan hanya boleh digunakan setelah pengguna menyetujui risikonya.

## Batas isolasi saat ini

- Source repository tidak pernah dipasang ke container. Backend menyalin file biasa, mengabaikan `.git` sumber dan path sensitif, menolak symlink/hardlink/special file, membatasi ukuran, lalu mengirim arsip melalui stdin ke tmpfs container. Git repository baru dibuat di copy. Hasil dikembalikan sebagai arsip yang divalidasi lalu ditukar atomik dengan snapshot private.
- Container runtime meminta `--network=none`, UID `65534:65534`, root read-only, tmpfs terbatas `/workspace`, `/tmp`, `/out`, drop semua capability, `no-new-privileges`, batas PID/memori/CPU, timeout, output cap, dan cleanup nama container. Git dijalankan dengan hook path dinonaktifkan, config global/system dibuang, filter command tidak diwariskan; Git hooks sumber tidak ditransfer.
- **Container memang dibuat dan dihapus berulang per operasi sandbox** (`git_status`, `git_stage`, `git_commit`, `pytest`, dan lainnya). Setiap panggilan mengirim snapshot privat, menjalankan satu operasi, mengimpor hasil tervalidasi, lalu menghapus container. Ini sengaja membatasi umur proses tak tepercaya; bukan daemon yang berjalan terus. Satu task normal dapat membuat beberapa container. Jika jumlahnya terus bertambah selama loop agen, periksa `workforce report`, status task, dan budget—loop model dapat memicu panggilan berulang. Container yang berhasil dibersihkan tidak akan terlihat pada `docker ps -a`.
- Task berjalan berurutan pada branch terisolasi dalam satu clone snapshot. Commit dibuat di snapshot saja; merge/push tidak tersedia. pytest dijalankan sebelum review pada working tree staged; reviewer menerima hasil tes; commit hanya sesudah review dan QA lulus. Tes yang memodifikasi workspace membuat QA gagal.
- Sandbox ini bukan VM security proof: container berbagi kernel Linux VM Docker Desktop; daemon/VM/kernel dan image harus dipercaya serta diperbarui. Host filesystem snapshot source tetap dibaca saat copy dan bukan snapshot filesystem atomik; mount points, races same-user pada workspace private, side-channel, kernel/hypervisor escape, bug Docker, hidden channels/egress, image supply chain dan kompromi daemon belum diuji independen. Docker daemon API host tetap privileged, meski socket tidak dipasang ke container.
- Belum ada checkpoint/resume, batas waktu keseluruhan run, approval gate umum untuk operasi produksi, audit independen, rollback otomatis, dan proteksi target sensitif yang setara OS account. Default izin menolak write/Git/test. Jangan menghubungkan proyek sensitif sampai review keamanan terpisah menerima risiko ini.

## Bukti pengujian live saat ini

- `WORKFORCE_SANDBOX_WORKSPACE_LIVE=1 ... pytest tests/test_sandbox_workspace_live.py`: **3 passed**; Git branch/commit, pytest mutation export, hook tidak tereksekusi, host sentinel tidak terlihat, root write/network test diblokir.
- `WORKFORCE_LIVE_TEST=1 WORKFORCE_SANDBOX_IMAGE=... pytest tests/test_phase2_live.py::test_live_workforce_repairs_disposable_bug_inside_sandbox`: **1 passed** dengan Ollama `qwen2.5-coder:3b`; task memperbaiki bug kalkulator, QA 2 tes lulus, reviewer dan commit workforce branch, source repo HEAD tidak berubah.
- `... pytest tests/test_phase2_live.py::test_live_cli_run_uses_sandbox_and_persists_results`: **1 passed**; CLI `workforce run`, DB status/report, isolated branch, dan QA lulus. Uji memakai state/HOME dan repository sementara.
- Regresi offline terakhir sebelum live docs: **356 passed, 12 skipped**; skipped adalah tes live opt-in. Hasil ini bukan penilaian audit eksternal.

Lulus tes ini memungkinkan eksperimen terkontrol pada repository disposable yang tidak sensitif. Ini **bukan** izin untuk StockMindAI atau produksi. Untuk konfigurasi target nanti, baca [panduan koneksi StockMindAI](STOCKMINDAI_CONNECTION_GUIDE.md), yang tetap menunda koneksi sampai review independen dan otorisasi eksplisit.