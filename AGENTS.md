# Verda çekirdeği: asistanlar için

Kod yazmadan önce `~/Dev/Verda/AGENTS.md` dosyasını oku. Bütün asistanların ortak kuralları orada: hangi bilgi hangi siteden alınır, girişler, bir site "hayır" derse ne yapılır, servisler.

- **Bu depo herkese açık.** Satıcı adı ve mesajı, hesap adı, anahtar ve `.local/` içeriği buraya girmez. Testlerde uydurma veri kullan.
- **`main`'e doğrudan gönderme yok:** dal → `.venv/bin/python -m pytest -q` → PR.
- **`~/Dev/Verda/v2` canlıdır,** servisler oradan çalışır. Orada dal değiştirme, kodu ayrı bir worktree'de yaz.
