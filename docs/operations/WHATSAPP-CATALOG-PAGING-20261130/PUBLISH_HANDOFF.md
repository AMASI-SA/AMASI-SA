# تسليم نشر كتالوج ميزان — PR #2229

## الحالة المثبتة

تم دمج [PR2229](https://github.com/AMASI-SA/AMASI-SA/pull/2229) دمجًا عاديًا في فرع `hotfix/prod-snap-meta-final` بتاريخ 30 نوفمبر 2026، الساعة **21:58:28 بتوقيت الرياض**.

| الهوية | القيمة |
| --- | --- |
| المصدر A | `de23783f6b250bc6121e1139f6a895801f142acd` |
| intent فقط B | `1dcf4bcdb4c3a84769f9948c0e2168ac849ebfba` |
| القاعدة J | `5560fe3706ea78f8ae59b19565587abaf43ebe0c` |
| الدمج M | `e4dd3b1604cc80908788a8294bb1fb4b74369f32` |
| runtime المتوقع | `rg5-d00e42b7d769b7bbfe8393850b00686560604c5c4b953b4bb81336010697f6e8` |
| نسخة أداة التشغيل المراجعة | `51e95d69bb2882a6737f05aea7b3c8ecf289ca88` |

والدا M هما J ثم B، وشجرته مطابقة لشجرة B. نجح119 اختبارًا للكتالوج والتخزين؛ جميع فحوص ما بعد الدمج11/11 وتشغيلاته3/3 ناجحة. تساوت أدلة البناء والإثبات والحزم الكاملة في تجربتي المضيفين. نجح25 اختبارًا صناعيًا لأداة التشغيل لدى الكاتب والمراجع المستقل؛ لا تجمع الإعادتين كأنهما50 اختبارًا مختلفًا.

**النشر الفعلي لم ينفذ في هذه المهمة.** قدّم المالك حالة الحارس الفعلية `active=false`، لكن المتصفح السحابي أعاد `Browser runtime unavailable` ولم تتوفر طرفية الخادم للمساعد. الإذن السابق بالدمج والنشر قائم. لا يحتاج المشغل إلى طلب إذن جديد، لكنه ينفذ البوابات الفعلية أدناه. الأدلة هنا ليست مصدر النشر ولا تُسحب كفرع تشغيل داخل `/app`.

## 1. التحضير والنسخ الاحتياطي

شغّل bootstrap التالي من طرفية Emergent الحقيقية. يفحص حالة المصدر والحارس، ويجلب الملفين من commit ثابت ويتحقق من بصمتيهما، ثم يبدأ التحضير. لا يحتوي على مفاتيح أو إعدادات ميزانية أو أوامر مالية.

يُنشئ التحضير نسخة فعلية خارج `/app` من `frontend/build` و**كامل** `frontend/.release` و`backend/release_identity.json` و`frontend/node_modules`، مع فحص المساحة والبايتات والأوضاع ونصوص الروابط. يحافظ على الملفات الأخرى ولا يقرأ أو ينسخ `backend/.env`. بعدها ينتقل من J إلى M فقط، ويبني بالمدخل الأصلي، ويتحقق من الواجهة والحزم ثم ينفذ الحارس الأصلي للتحضير وفحص ما قبل النشر.

```bash
#!/usr/bin/env bash
# Evidence-only bootstrap for the independently reviewed PR2229 operator.
# This downloads only pinned helper bytes; deployment source remains protected M.
set -euo pipefail
umask 077
cd /app
python3 -B - <<'PY'
import hashlib, json, os, pathlib, stat, subprocess
root = pathlib.Path('/app')
def stop(message):
    raise SystemExit(message)
if root.resolve() != root or not (root / '.git').is_dir() or (root / '.git').is_symlink():
    stop('STOP: run from the real /app checkout.')
def git(*args):
    return subprocess.check_output(['git', '-C', '/app', *args], stderr=subprocess.PIPE, timeout=45).decode().strip()
if git('rev-parse', '--show-toplevel') != '/app':
    stop('STOP: wrong checkout.')
if git('rev-parse', '--absolute-git-dir') != '/app/.git':
    stop('STOP: unexpected Git directory.')
if git('symbolic-ref', '--short', 'HEAD') != 'hotfix/prod-snap-meta-final':
    stop('STOP: unexpected source branch.')
if git('rev-parse', 'HEAD') not in {
    '5560fe3706ea78f8ae59b19565587abaf43ebe0c',
    'e4dd3b1604cc80908788a8294bb1fb4b74369f32',
}:
    stop('STOP: source head changed; do not reset it.')
if git('status', '--porcelain=v1', '--untracked-files=no'):
    stop('STOP: tracked files changed; preserve them.')
if git('remote', 'get-url', 'origin') not in {
    'https://github.com/AMASI-SA/AMASI-SA',
    'https://github.com/AMASI-SA/AMASI-SA.git',
    'git@github.com:AMASI-SA/AMASI-SA',
    'git@github.com:AMASI-SA/AMASI-SA.git',
}:
    stop('STOP: unexpected origin.')
trusted = {
    'scripts/production_release_guard.py': '4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a',
    'scripts/emergent_deployment_adapter.py': '17a15c0bbfeebed20b8bc3d17e7fc385684f7b4c345a4e805b7095bb12abd3e4',
    'backend/frontend_build_identity.py': '7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
    'backend/release_protocol_v5.py': '1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef',
}
for relative, expected in trusted.items():
    path = root / relative
    if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        stop('STOP: reviewed release tooling changed.')
lease_dir = root / '.git/mezan-production-release.lock'
for path, directory in (
    (root / '.git/.mezan-production-release.lock.operation.lock', False),
    (lease_dir, True),
    (lease_dir / 'lease.json', False),
):
    if os.path.lexists(path):
        info = path.lstat()
        valid_kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if stat.S_ISLNK(info.st_mode) or not valid_kind or (not directory and info.st_nlink != 1):
            stop('STOP: unsafe release-state path; preserve it for review.')
result = json.loads(subprocess.check_output(
    ['python3', '-B', 'scripts/production_release_guard.py', 'status'],
    stderr=subprocess.PIPE, timeout=45))
if result.get('active') is not False or result.get('incomplete_lease_directory'):
    stop('STOP: a release lease is active or incomplete; do not clear it.')
print('Initial source and inactive guard checks passed.')
PY
catalog_ops_dir="$(mktemp -d /tmp/catalog-2229-ops.XXXXXX)"
catalog_helper_commit='51e95d69bb2882a6737f05aea7b3c8ecf289ca88'
catalog_helper_base='docs/operations/WHATSAPP-CATALOG-PAGING-20261130/operators'
git fetch --no-tags origin refs/heads/codex/whatsapp-catalog-publish-evidence-20261130
git merge-base --is-ancestor "$catalog_helper_commit" FETCH_HEAD
git show "$catalog_helper_commit:$catalog_helper_base/catalog_2229.py" > "$catalog_ops_dir/catalog_2229.py"
git show "$catalog_helper_commit:$catalog_helper_base/catalog_2229.sh" > "$catalog_ops_dir/catalog_2229.sh"
printf '%s  %s\n' \
  'a446f7347216b0f679bce9873ed178f27a912289bd18d5924f5791bd126c3b88' "$catalog_ops_dir/catalog_2229.py" \
  'ef27803ae5610c17f5ba380f571ef021bd759c5ee60cc0980df713a6f107d3e4' "$catalog_ops_dir/catalog_2229.sh" \
  | sha256sum --check
printf 'CATALOG_OPERATOR=%s/catalog_2229.sh\n' "$catalog_ops_dir"
bash "$catalog_ops_dir/catalog_2229.sh" prepare
```

احتفظ بسطرَي `CATALOG_OPERATOR=` و`HANDOFF_PATH=`. سيظهر في نهاية النجاح `ready_to_publish: true` مع هوية M/runtime أعلاه. قد يأخذ النسخ والبناء وقتًا؛ سجلاتهما داخل مجلد التسليم الخاص.

إذا خرج `blocked` أو فشل أمر، احتفظ بالمخرجات والمسارين. لا تحذف الحجز، ولا تستخدم reset/clean، ولا تعاود النشر لتجاوز الخطأ. تبقى النسخ الاحتياطية وأي حجز محفوظين للفحص.

## 2. النشر الواحد

بعد نجاح التحضير وفحص ما قبل النشر، اضغط **Re-publish changes / نشر التغييرات** مرة واحدة في منصة Emergent. هذه الأداة لا تضغط الزر ولا تزعم النشر تلقائيًا.

إذا تأخر الضغط على النشر، حدّث فحص الجاهزية باستخدام المسارين الفعليين اللذين طبعهما الأمر، دون إعادة البناء أو التحضير:

```bash
bash /tmp/<actual-operator-directory>/catalog_2229.sh prepublish \
  --handoff /tmp/mezan-catalog-2229-<actual-suffix>/handoff.json
```

انتظر **Deployment Succeeded جديدًا لهذا النشر**. احتفظ بمعرف النشر ووقته الفعلي مع المنطقة الزمنية. لا تستخدم إشعار النجاح السابق للوحة ميزان #2230.

## 3. التحقق من الإنتاج وإغلاق الحجز

استخدم معرف ووقت النشر الحقيقيين؛ المثال أدناه يوضح أسماء القيم ولا يضع نجاحًا افتراضيًا:

```bash
bash /tmp/<actual-operator-directory>/catalog_2229.sh verify \
  --handoff /tmp/mezan-catalog-2229-<actual-suffix>/handoff.json \
  --deployment-id '<actual-new-platform-deployment-id>' \
  --succeeded-at '<actual-success-time-with-timezone>'
```

التوقيت المقبول ISO8601 مع `Z` أو `+03:00` مثل صيغة `YYYY-MM-DDTHH:MM:SS+03:00`. تُسجل مشاهدة المنصة بوصفها دليلًا قدمه المشغل. الأداة تتحقق من الحجز الخاص المحفوظ تحت القفل الأصلي ثم تستدعي **التحقق الرسمي الكامل ذي الفحوص الثلاثة**. النجاح النهائي يتطلب هوية A/J/M/runtime الصحيحة و`official_verified: true` و`final_guard_inactive: true`.

إذا فشل التحقق بعد ظهور نجاح المنصة، تبقى الحالة `verification_pending`. أعد **التحقق نفسه فقط بالمعرف والوقت نفسيهما** بعد معالجة السبب؛ لا تعد التحضير أو النشر. لا تُمسح حجوزات العمليات الأخرى.

## حدود هذه الدفعة وتسليم البوت

هذه دفعة مصدر الكتالوج. `search_candidates` يتيح اكتشاف المرشحين من النطاق المحدد، ودُفعات خمسة مع مؤشرات متابعة؛ القراءة بمعرف المنتج تتجاوز قوائم الخمسة. على مستهلك البوت متابعة الصفحات واختيار المطابق دلاليًا، وحفظ المعروض وبقية المرشحين، وفهم الرابط والصورة وإرسال الصور الرسمية وفق عقد التسليم. نجاح اختبارات المصدر لا يثبت أن البوت المنشور تبنّى هذه القدرات.

القسم الصريح لا يتوسع إلى أقسام أخرى. غياب قسم باسم طلب العميل لا يمنع البحث على مستوى الكتالوج مع مطابقة الموديل. لا تتحول المهلة أو تجاوز حدود العمل أو غموض الصورة إلى ادعاء «غير موجود».

تواريخ الإنشاء الأصلية غير موجودة في الصفوف40 التي فُحصت؛ لذلك يرفض وضع الترتيب الزمني الصارم ادعاء حداثة غير مثبتة. ترتيب المصدر وترتيب المبيعات وضعان منفصلان، ولا يُعرض أي منهما كأنه ترتيب موثق بالتاريخ. حالات الحوار والصور43 المقترحة ما زالت غير منفذة هنا، والقبول الحي المشترك مطلوب قبل تفعيل المسار عند محادثة البوت الأخرى.

الطلبات والإيصالات/OCR والمفاتيح والميزانيات والسجلات محفوظة. مسودة #168 وحزمة #174 والعمل الآخر مستقلة. لا تتضمن هذه الأداة أي تفعيل لمستهلك واتساب.

## الأدلة

- [إيصال الدمج](MERGE_RECEIPT.json)، و[حالة الحارس التي قدمها المالك](OWNER_HOST_STATUS.json).
- [فحوص ما بعد الدمج](POSTMERGE_CI.json)، و[المراجعة المستقلة للأداة](OPERATOR_REVIEW.json).
- [حالة التنفيذ](STATUS.json)، و[التحضير](RELEASE_PREPARATION.json)، و[التفاصيل](VERIFICATION.md).
- [العقد المجمد](https://github.com/AMASI-SA/AMASI-SA/blob/de23783f6b250bc6121e1139f6a895801f142acd/docs/operations/WHATSAPP-CATALOG-PAGING-20261130/API.md) و[تسليم محادثة البوت](https://github.com/AMASI-SA/AMASI-SA/blob/de23783f6b250bc6121e1139f6a895801f142acd/docs/operations/WHATSAPP-CATALOG-PAGING-20261130/BOT_HANDOFF.md).
