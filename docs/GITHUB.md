# GitHub (مستودع خاص)

- المستودع: `abdulqawiatef99-cyber/pharmacy-system` (Private)، متصل ومرفوع بتاريخه كامل منذ 2026-10-24.
- **الفروع:** `main` = قناة تحديث الصيدلية (زرار "تحديث" في البرنامج بينزّل الحزمة الموقّعة `update-main` اللي بتتبني مع كل دمج في `main`؛ `docs/SMART_UPDATE.md`)،
  فمبيتحركش غير بموافقة المالك. `develop` = الدمج اليومي. فروع الشغل: `claude/<issue>-…` و`codex/<issue>-…`. القواعد في `AGENTS.md`.
- **CI:** `.github/workflows/ci.yml` (اختبارات Linux على 4 أجزاء في نفس الوقت + فحص الأسرار على كل PR؛ Windows على PRs لـ main وعلى develop) و
  `update-bundle.yml` (حزمة التحديث الموقّعة `update-main` / `update-develop` مع كل دمج) و
  `windows-installer.yml` (مثبّت للمراجعة بالتشغيل اليدوي بس، بيتنشر pre-release `installer-review`؛ مفيش مثبّت جديد للصيدلية، و`installer-latest` آخر مثبّت من 22/11 ومابيتحدّثش).
- **ممنوع** ترفع `data/` أو `backups/` أو فواتير أو بيانات حقيقية أو ملفات تصدير E-Stock؛ `.gitignore` و`scripts/check_secrets.py` بيمنعوها
  (فعّل الحماية على جهازك: `python scripts/check_secrets.py --install`).
- مفتاح `ANTHROPIC_API_KEY` ومفتاح التحديث في متغيرات البيئة أو ملف على الجهاز بس، عمره ما يتكتب في الكود.
- الإصدارات: tag بالشكل `v0.4.0` عند كل دمج معتمد في `main`.
