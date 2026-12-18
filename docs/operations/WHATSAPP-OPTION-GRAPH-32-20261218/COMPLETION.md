# اكتمال نشر ميزان — إصلاح حدود خيارات WhatsApp #2495 / PR #2496

سُجّل اكتمال نشر هذا الإصلاح على ميزان عند **18 ديسمبر 2026، 00:36 UTC**. هذا سجل للنشر المرصود، ولا يقرر أن رأس فرع الإنتاج الحالي ما زال M. التغيير التشغيلي هو توسيع حد سجلات conditional option graph من 8 إلى 32، مع بقاء حواجز الهوية والرسوم والمخزون والشروط والدورات وSKU وواجهة v1 والمصادقة كما هي.

| الهوية | القيمة المثبتة |
| --- | --- |
| الأساس J | `8d3aec77461d36acffc391803036d74030af1490` |
| مصدر التطبيق A | `e001f1059c1f0111b9d061b0e682d135ffec9f3b` |
| intent-only B | `469f253df8cc90a712d7759a38883d45a716d6ec` |
| deployment M | `49448dad91c97436bec1050f7b83fc27053f5d4b` |
| runtime release ID | `rg5-9d6fe987211418fe6a2af349a6497182a8717ddaa6bba05df11cf913577c9463` |
| Frontend artifact tree | `a7bdc4be31d4ba96fbc766054644e058bb575aa5ac0e440f15e2cd584f3a838c` |

A سلف لـM، وشجرة M مساوية لشجرة B، والفرق A→M هو `release/release-intent-v5.json` وحده. بقي `source_git_sha` مساويًا لـA، وسُجّل M منفصلًا كهوية deployment. لم يُعد هذا التوثيق كتابة A أوB أوintent النشر.

## الدليل المرصود

نجح `prepare` و`prepublish` الأصليان ببروتوكول v5، وحدثت نقرة **Re-publish واحدة**. ظهرت واجهة خضراء بالنص الفعلي **`Deployment finished` — Dec 18 03:36 AM** وبالـmarker الجديد `f827d68`؛ وانتقل `0065088` إلى السجل. ظل عرض عداد الواجهة محدودًا عند100؛ لا يُستنتج منه ارتفاع عدد النشرات.

خرج أمر الفاحص الرسمي التالي بـ`rc=0`، وأعلن `verified=true` وثلاث checks متتالية مطابقة لـA وM والـruntime ID أعلاه؛ ثم كان وضع الحارس النهائي `active:false`:

```bash
python scripts/production_release_guard.py verify --url https://mezansalla.com
```

سجّل الفاحص قيمتين متمايزتين لـ`boot_started_at` عبر checks الثلاثة. هذا لا يثبت عدد replicas أو واقعة restart محددة. وتضم قائمة `frontend_checked_requests` المعادة **780 سجلًا من ملاحظة الواجهة الأولى**؛ فهي ليست إجمالي طلبات checks الثلاثة ولا حركة العملاء أو عدد النشرات. يعيد الكود هذه القائمة من `observations[0]`، بينما يعد `checks` جميع الملاحظات الثلاث. تفاصيل الواجهة الأخرى المعادة من الملاحظة الأولى:3 سجلات shell-cache و2 service-worker records.

بصمة stdout الرسمي: `59bfe913b3013d27dbb4a44966c81267bfd01443881ac9cc6b7c6320c8ac3122`، بحجم43685 بايت. وبصمة ملخص الملاحظة المنقح: `fb931090b7311843f85dccc79d80d6255d20da0e2449b3a41c2b775af52a9880`. تسجل [COMPLETION.json](COMPLETION.json) باقي hashes وأسماء أدلة المالك دون نسخ manifests أو environment values أو بيانات العملاء.

## رفض cache ثم قبول المسار الأصلي

رفضت المحاولة R1 في `/app` المصدر رفضًا صارمًا (`exit=1`): `Backend runtime source contains prepackaged bytecode: __pycache__`، ولم تقبل intent ولم تنشئ lease أو تنشر. نجحت clean-clone rehearsal R2 بـ`exit=0` مع تحقق مستقل للواجهة والحزم. حُفظ ملفا `.pyc`، بإجمالي120563 بايت، بصورة قابلة للاسترجاع تحت `/app/.release-preserved/whatsapp-2495-e001f105-cache-r1/backend-pycache`، مع حفظ bytes/modes/inodes ودون حذف. بصمة preservation manifest هي `f1f053f67655b404bd53e4b183588dd63a7d51c70d5b8322ae0e8d1f000e6c66`.

بعد ذلك نجحت canonical R3 عبر dispatcher و`yarn build` الأصليين بـ`exit=0`، مع تحقق المخرجات وحدود الحزم قبل إنشاء lease. لم تُخفف فحوص cache أو source أو Release Guard. بصمة سجل R3: `4fa67d7703be7d4e7714043683220a1bd1df502429e4930dc8e7c7f20ab1db13`.

نجح [catalog لـA](https://github.com/AMASI-SA/AMASI-SA/actions/runs/50183478143) و[readiness لـA](https://github.com/AMASI-SA/AMASI-SA/actions/runs/50183478150)، ثم [catalog لـB](https://github.com/AMASI-SA/AMASI-SA/actions/runs/50185279437) و[readiness لـB](https://github.com/AMASI-SA/AMASI-SA/actions/runs/50185279472)، بما فيها clean-clone adapter على Host Node20 و24. لا توجد دعوى أن جميع CI خضراء: بقي [فشل Track F غير المطلوب](https://github.com/AMASI-SA/AMASI-SA/actions/runs/50185279309) معروفًا، ولم يتغير الاختبار أو أي من ملفي المصدر المعنيين بين J وB؛ لم تُعد baseline CI كاملة ولم يُجر إصلاح مالي أو bypass لهذا الفحص.

## حدود السجل والخطوة التالية

أظهر fresh fetch لاحق لدى المالك أن `origin/hotfix/prod-snap-meta-final` صار `76facb5f959bb333c7a9c662ce5a50a8d56cd4ee`. لا يثبت ذلك نشر هذا الرأس اللاحق، ولا يحوّل سجل00:36 إلى ادعاء أن الرأس الحالي ما زال M.

يخص الاكتمال **نشر ميزان فقط**. ظل OVH على369؛ مصدر CSA المرشح `19d10bcb754da9ed140d9bc00cf2c59d8d8c9986` مقبول ونُشرت حزمته، ولم يُنشر على OVH. ما زالت genuine373 وقبول المتحكم والقطع اللاحق وlive WhatsApp QA معلّقة. هذا السجل لا يثبت وحده نجاح التسعير النهائي أو المخزون في محادثة WhatsApp بعد نشر ميزان. لم تُنفذ كتابة مالية أو إعلانية أو طلب أو دفع ضمن هذه العملية.

هذه الملفات checkpoint توثيقية على `codex/whatsapp-option-graph-32-completion-20261218` منM. يراجعها الجذر ويحفظها على هذا المسار المستقل؛ لا تُدمج ضمن عقد الإنتاج A→M intent-only، ولا تُعاد خطوات النشر بسبب هذا التوثيق.
