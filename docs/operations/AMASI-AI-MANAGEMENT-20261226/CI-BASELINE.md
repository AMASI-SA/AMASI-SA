# دليل CI وتمييز فشل الأساس

## تصحيح مستهلك الحجز في مصدرA3

المصدرA2 `ebc2b29393d14d641699264b7d5d2061d500303d` نجح في822 حالةAMASI/inventory وفيبوابة164runtime والتدقيق الصارم، و9596 حالةتشغيلية+151subtests و113demand-read، و7780 أهلية مخزون، وأمان136حزمة/6000اختبارواجهة والبناءgoverned. هذه نتائج تاريخية لذلك المصدر، لا نتائجCIلـA3.

أوقف فحص جميعchecks تجهيزB قبل نسخ النية، بسببG47 run51992201688/job160752810926:64passed/1failed فيمجموعةnative65. fixtureحجزالبكجناقص الهوية أعاد409lot_unavailable قبل كود الرفضreserved_quantity المنتظر. baselinePR2571tested00268/tree2c277 المطابق للإنتاج9263 نجح65 معالأوامر والـfixture والـworkflowنفسها؛ لم يُصنَّف الفشل على أنهسابق أوعشوائي.

المراجعة كشفت أيضًا تكرارًا فعليًا: `_post_lines` يأخذ reservedالمثبت منالإسقاط الجديد ثم يضيفbundleholds ثانيةً. يحذفA3 شرط الجمع الثاني فقط، مع بقاءرفضunknown/held/issues وcounted<reserved. دوال الخدمةالـ31 الأخرى والاستيرادات والثوابت والصلاحيات والقبول والأقفال والمعاملة والفترات والتكلفة والكاتب المختوم باقية؛ فحصASTومراجعتان مستقلتان تؤكدان النطاق.

اختبارMongo الجديد فشل فعليًا قبل التصحيح (2 إلى3 معحجز2)، ثم نجح بعده بقيد1000هلالات debit=credit والتحقق الأصلي للقيد، معثبات متوسط10 والقيود السابقة والحجز. حالةmixed تبدأمنفاتورة واستلامأصليينبكمية4،ثم direct1+bundle2 يسمحانالنقص إلى3 ويحفظانالمحجوز. الحالةالناقصةالسابقة أصبحت اختباررفض صريح يثبت ثبات8سلطات. assertionsالحالة الأصليةreserved_quantity وphysical2 باقية معfixtureيُنتجهnativeallocator.

نجحت مجموعةnativeالخماسية الأصلية مع3حالاتمضافة:68passed0failures/errors/skips خلال100.90s، و50scopeعلىفرعالمراجعة خلال5.64s. المصدر SHA256 `8ef4c52d14770fd6362155fc558e6ed381aafcb4fced52916e046caa7dea3a98`، والاختبار `8e38c39ec98bb3933609d2f00a61ccc34e02a74cbe7b8936353e95f65367ecce`. REPAIR-FREEZE SHA256 `aa594691a6d89b2126179b838b17874436d98c9f35263fe8f7e03b8739219c1b` والمراجعة `68ea0eb4a0cbc88a00a7703d24ade288120508e37e1a9b13f23e7ff9413edeb5`؛ الأدلةالمطلقةخارجالمستودعات تحت `C:/Users/amasi/.codex/checkpoints/amasi-g47-ebc2-failure-20261226/`.

أُضيف فقطمساراالخدمة واختبارها المراجعان إلىنطاقهذهالمهمة؛ لا توسيع عام للكتابات أوتغيير لقائمة146أوبواباتالأمان. يستلزمA3 بواباتCIوبناءA/B ومرشحًا جديدًا ثمintent-onlyB؛ لم تتغير النية القديمة ولمتُنشأlease أويجرنشر/كتابةإنتاجية.


## مصدر المراجعة الحالي من9263

فرع `codex/amasi-ai-management-r1-current-20261226` يبدأ مباشرة من الإنتاج `9263e6b7e0badb1a23b01f172b1c6a97732de2c8`. دلتا المهمة انتقلت منWIP دون ملف النية؛ قبل إضافة إصلاح الاستهلاك طابقت شجرة التجميع `c2396645c1dcd3a2a970e77b9140687686cfb93f` ناتج `git merge-tree` الأصلي تمامًا، مع حفظ مسارات رفع الصور السبعة. التغيير في تعريف الفرع حرفي داخلscope واختباره؛ لا تغيير للـallowlist القديم146 أو بوابات الأمان أو الحارس.

نجحت179 حالة متكاملة محليًا خلال46.17s: أهلية المخزون والحجز وسلة والتبني والمبالغ والتوجيه ونطاق الفرع. استُعمل helper المخزون المادي الأصلي على27462/operationalphysical دون تعديل. لم تعمل حالتاRSS الأصليتان علىWindows، وتعملان دون ترشيح في ملف projection كاملًا علىLinuxCI. لا تنسب هذه النتيجة إلى فحص الموارد.

ثم أضيفت3 حالات قبول استهلاك على Mongo الفعلي بالـrunner الأصلي وقواعدUUID المنظفة. نجحت56 حالة ملفSalla عند المؤلف، ومنها3 الجديدة؛ ونجحت3 الجديدة على checkout الحالي خلال7.94s مع replicaSet صريح على27426. استعملت projection جلسةMotor ومعاملة snapshot فعلية، وكانت physical=available بالقيم8/8/7، وreserved=held0 وجميع المجموعات قبل/بعد مطابقة. مصدر القارئ بقي SHA256 `1c941ba8954f952b60a904eae67e3b6a4daa246b47c9b22e8b1c3a891b2ae7a6`، والاختبار `1ca32dcd3774d82d65be91edeffe273d9747a221f8bc6e6e11897cd4bdf98a09`. لا تغيير لدوال المرشح والمتبقي والمبالغ أوأي writer.

فشل [بناء9965، run51985572630/job160731738729](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51985572630/job/160731738729) في تصنيف المصدر قبل البناء، بسبب تاريخintent الموروث، مع checkout9965 صريح. لم يُستخدم synthetic merge، وتقدم9263 حدث بعد الفشل. الفرع الجديد يحفظ الحارس ويزيل هذا التاريخ من lineage المراجعة، ولا يعفي أي فحص. فحوص9965 التشغيلية والمخزون والمقارنة وعقودAMASI نجحت؛ لا تُنسب إلى المصدر الجديد.

يظل CI الكامل الدقيق وبناءA/B وحفظintent-onlyB والتحقق الحي مطلوبة. لا lease أو/app أوكتابة إنتاجية أوتفعيل إنفاق. أدلة القبول المحلية المنقحة في `STATUS.json` وملفاتcheckpoints المشار إليها؛ يسجل #2563 هويات commits وPR وCI اللاحقة.


## مقارنة Linux الكاملة على الإنتاجc315

شُغّل workflow الأصلي مرة واحدة على فرع الإنتاج، بعد التحقق من عزله وصلاحية`contents:read` وعدم وجود نشر أو كتابة إنتاجية: [run51978417959/job160709039176](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51978417959/job/160709039176). checkout الفعليc315097c4d90cc264ce9b4cf54062caa4e0e1800 وشجرته54270eee55973c762d890dc2d2b6572c593ac3da. نجحت40 حالة مرجع و40 حالة أساس مقروء، ثم فشل39 ونجحت حالة واحدة منruntime دون تجاوز أو أخطاء إعداد.

تطابقت أحكام الحالات الأربعين مع0701، وكل43 استجابةruntime المنفذة تطابقت حرفيًا؛ وكذلك164 استجابة للمرجع و164 للأساس المقروء. البيئةLinux/Python3.11.18/Mongo8.0.12 ومسمىreplica ومجموعات التبعيات والـworkflow/plugin متطابقة. تختلف معرفات قواعد الاختبار/ObjectId في سجلات التدقيق، ويختلف ترتيب أوامرGoogle في7 حالات؛ مع الاحتفاظ بالمرشحات والإسقاطات والعمليات وتطبيع أسماء قواعد الاختبار فقط تطابقت مجموعات الأوامر43/43. لم يُعفَ اختلاف الترتيب من العقد الصارم.

هذا يثبت أن الإخفاقات المرصودة تسبق المهمة علىLinux أيضًا. لم تُنفذ بقية طلبات الحالات الفاشلة أو خطوات الانحدار اللاحقة؛ لا ادعاء باكتمال164 طلبruntime. الأدلة الخارجية في`C:/Users/amasi/.codex/checkpoints/amasi-dashboard-production-c315-20261226/`، بحجم41.7MiB و22 ملفًا مفهرسًا. SHA-256 لملفCOMPARISON.json هو`b30cf93c1f3d03a84bbfb01a54bb888a05adf80c168163260c9eec72b4581208`، ولـEVIDENCE-SHA256.txt هو`44554ebf755a1671495262eb1c386169b6b2428bd60b6b120347cfcb36b010fd`.

الاستجابات المشتركة لا تغير قيمة مالية قديمة؛ تكشف المقارنة حقول اكتمال وملاحظات مضافة وحقل مجموع رسوم معلوم مشروط، لم ينتجها امتداد التوقعات الحالي. يجري إصلاح هذا الامتداد بالآلية المستقلة الموجودة وبيانات05b الثابتة، دون تبديل المرجع أو نسخruntime إلى التوقعات أو إرخاء تدقيق المصدر. لا يعتبر الإثبات إعفاءً أو نجاحًا للبوابة.

اكتمل الإصلاح المحلي في ملفيhelper واختباره فقط:63 سطرًا إضافيًا للامتداد و94 للاختبارات. نجحت275 حالة مركزة دون تجاوز، وتم التحقق من164 مدخلًا ثابتًا، و43 استجابة مسجلة كاملة مع تدقيق القراءات الأصلي، ورفض15 تغييرًا للبيانات/المبالغ/القراءات. أثبت فحص الحفظ أن كل قيمة قديمة وتسلسلها النصي باقٍ بعد استبعاد المسارات الإضافية المصرح بها من **فحص الحفظ فقط**؛ المقارن الفعلي لا يستبعدها بل يقارن JSON كاملًا.

اشتقاق الملاحظات مرتبط بطلبَي05b الاختباريين1000010 و1000014 وبنطاق الحالات الموجود. الرسم المثبت صفرًا يُعد مسعّرًا، والإعلانات والصفوف غير المسعرة لا تثبت ذلك. حقل المجموع المعلوم ينسخ المبلغ المشتق أصلًا عند نقص الرسوم واكتمال عملة المبيعات ووجود تسعير، ولا يملأ صافي ربح أوتحصيل أوعملة مجهولة. بقيت دوال الحالات والتجميع والتقريب وتصحيحTamara والاستيرادات السابقة كما هي، وراجع وكيل مستقل الفرق والبصمات دون العثور على انحراف.

بصمةhelper المجمد`b551e87add612dce7726047cc05ff7f24474bec4c4a199579e34c8148b42fd79` واختباره`6037b05e0b50ee02bdeef2b423f9d41593af77caf76e3d66a255cc1ad0374287`. الأدلة الخارجية في`C:/Users/amasi/.codex/checkpoints/amasi-fee-oracle-review-20261226/`. أضيف المساران المراجعان حرفيًا لنطاق المهمة، واستخدمت خطوةCI مستقلة سياق الاستيراد الأصلي للـhelper. بقيت قائمة146 وبصمات فحوصها الأصلية؛ لا تغيير فيruntime أوgolden أوplugin أوread-audit أوحارس الإصدار. يلزم تشغيلLinux الكامل للطلبات الـ164 قبل اعتبار البوابة ناجحة.

اكتمل التحقق الكامل على المصدر`f3e527a867c2536b9156be387359d90733b3e1ed` وشجرته`f3ae55d938f5b76f6a88704b36389ab313a012eb`: [run51982461132/job160721860493](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51982461132/job/160721860493) ناجح. نجحت40 حالة مرجع و40 حالة أساس و40 حالةruntime، وسُجلت **164 استجابةruntime فعلية** باكتمال العضوية، ثم742 اختبار انحدار و48 اختبارًا فرعيًا، دون فشل أو تجاوز أو أخطاء. نجحت خطوة`Require complete evidence and zero skipped tests` الأصلية، بما فيها مقارنةJSON كاملة وتدقيق القراءات الصارم لكل164. هذا النجاح يختلف عنreplay43 المحدود السابق، ولا يعد نجاحًا لمصدر لاحق لم يُختبر.

أثرGitHub رقم17924989174، وبصمةzip`7196de993d594e97a3d778c15647dc350047ca9459a69e564fa0e4d516993592`. الأدلة الخارجية في`C:/Users/amasi/.codex/checkpoints/amasi-ci-f3e-20261226/`؛18 ملفًا مفهرسًا بحجم26.7MiB. بصمةRESULT.json هي`b9bbbdd9dfd6736a60c6d73a7b44db3884380bdfbe56bc30fa233fcc0758202d`، وبصمةEVIDENCE-SHA256.txt هي`eb0fd0a2cbeca7e813eaf1440e530ae1b735005f90e1c8f79c705b4e03805b40`. بقيت43 استجابة قديمة ضمن164 مطابقة لقيمها السابقة. نجحت كذلك664 حالةAMASI وخطوةhelper33، وأمان136 حزمةbackend و6000 اختبار واجهة دون استثناءات. لا نشر أوlease أوتفعيل إنفاق.

سجل تحقق مستقل بتاريخ26 ديسمبر2026. لا يمثل موافقة نشر أو تفعيل مهام أو حملات. لم يعدّل المراجع مصدر التطبيق أو الاختبارات أو ملفات النية أو المراجع الذهبية؛ التعديل الوحيد المصرح له في المستودع هو هذا التقرير.

الهويات المفحوصة:

- أساس الإنتاج المدمج: `c315097c4d90cc264ce9b4cf54062caa4e0e1800`.
- checkpoint الأول المفحوص: `6d529472b5f3293143b7c8b46e6c0effe30dbf96`.
- checkpoint الإصلاح اللاحق: `21baa63cbb14df56ebefdbec31d1511164ecfd69`.
- مرجع اختبار لوحة البيانات المجمد: `05b159dc4183f14adc7c370bfbd8014d8858e6b8`؛ مرجع قراءات الإنتاج داخل البوابة `2a7740359451a538be8df373266c4c92ca1a57c8`.

## الإصدارات والأمان والبناء على6d529472

| الدليل | نتيجة التحقق ومجاله |
| --- | --- |
| [أمان الخادم، job160676032960](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963254/job/160676032960) | نجح على checkout الرأس الدقيق6d529472. تحقق backport Pillow وImageMath، ثم اكتمل التدقيق الصارم لـ136 حزمة. لم يُعامل وجود التنبيه التاريخي وحده بوصفه إصلاحًا؛ أثبت الفاحص الحزمة المصححة. |
| [أمان الواجهة، job160676032650](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963254/job/160676032650) | نجح على checkout الرأس الدقيق6d529472، وأكد خرج البناء `git_sha` نفسه. ملخص تدقيق تبعيات الإنتاج406 حزم: صفر تنبيهات بجميع درجاتها، `Audit exceptions: NONE` و`Blocking advisories: 0`. نجحت210 حالات Node و515 مجموعة Jest تشمل5988 اختبارًا، وبناءان Vite في7.97 و7.81 ثانية. |
| [بناء G47، job160676032356](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963031/job/160676032356) | checkout الرأس الدقيق6d529472؛ نجح `yarn install --frozen-lockfile --non-interactive` ثم Vite8.2.6، بتحويل7886 وحدة وبناء في5.06 ثانية. يثبت توافق القفل والبناء العادي للمصدر المفحوص. |

هذه النتائج تثبت نطاق الاختبارات والبناء المذكور. لا تثبت إصدارًا مراجعًا قابلًا للنشر أو نشر أدوات ChatGPT الفعلي. لم تُضف هذه المهمة إعفاء إلى التدقيق.

## أسباب الفشل التي حُددت على6d529472

- [عقود أماسي، job160676032503](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963218/job/160676032503):371 نجاحًا و24 فشلًا وحالتا تجاوز. فشلت حالات منع الموظفين الـ24 في إعداد الاختبار عند تعداد `router.routes`؛ الكائن `_IncludedRouter` في FastAPI0.140.0 لا يملك `methods`. لا يُنسب إليها تحقق HTTP ناجح قبل التصحيح. حالتا التجاوز هما اختبارا TikTok الأصليان لغياب `TEST_TIKTOK_MONGO_URL`، وليستا عدم دعم للمنصة.
- [اختبار الموظفين، job160676031693](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963026/job/160676031693): مولّد المتطلبات انتقى القيود ذات `==` وحذف مساري `--find-links` المحليين، فطلب Pillow13.0.0+mezan.1 من سجل لا يحوي الحزمة المحلية. الاتجاه الصحيح هو حفظ المسارين الأصليين والقيد المصحح؛ لا تخفيض إلى PyPI13.0.0 أو تغيير سياسة التدقيق.
- [جاهزية إصدار الواجهة، job160676031973](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963040/job/160676031973): رفضت بوابةv5 المصدر مقابل النية الموروثة، ثم رفضت انتقال المصدر بسبب تاريخ تعديل ملف النية. شجرة النية بينc315 و6d متطابقة، لكن `git rev-list --full-history c315097c4d90cc264ce9b4cf54062caa4e0e1800..6d529472b5f3293143b7c8b46e6c0effe30dbf96 -- release/release-intent-v5.json` يعيد التزام الدمج `b9de659a134e554091fdaf1518c772474462904f`. إضافة تعديل مصدر جديد وحدها لا تزيل هذا التاريخ. يلزم لاحقًا انتقال مصدر نظيف منJ المراجع مع حفظ فرعWIP، ثم إجراءاتA/B الأصلية؛ لم تُعدّل البوابة أو تُنشأ نية بديلة بهذا التحقق.

## إثبات حالة واحدة على أساس الإنتاج

[بوابة لوحة البيانات على6d، job160676031454](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51967963029/job/160676031454) سجلت39 فشلًا ونجاحًا واحدًا و62 حالة خارج الاختيار. أول اختلاف JSON يضيف بيانات رسوم قائمة مثل `has_priced_orders` و`observations` و`observation_count`، مع تطابق المبلغ160.47 عند موضع الاختلاف. لم تتغير ملفات `backend/dashboard*` أو محول الاختبار بينc315 و6d؛ مصدر بيانات الرسوم موجود أصلًا في `d30e78ff4eccd0092658b70d8b152da01b5ceaab`.

لإثبات التنفيذ، استُخرجت ملفات backend من Git عندc315 وملفات الاختبارات المجمدة عند05b159 إلى لقطة خارج المستودع، دون تغييرها. استُخدمت المراجع الذهبية ودليل القراءات من أثر CI نفسه. شُغّلت حالة واحدة فقط:

```text
tests/test_dashboard_b_index_cooperative_correctness.py::test_dashboard_mixed_permissions_and_tenants[current_month_mixed]
```

من مجلد `baseline-c315/backend` داخل دليل الأدلة أدناه، وبـ`PYTHONPATH` مرتبًا إلى backend الأساس ثم اختبارات المرجع ثم اختبارات الأساس، نفذ Python البيئة الموجودة الأمر:

```powershell
python -m pytest --noconftest --import-mode=importlib -p no:cacheprovider `
  -p dashboard_runtime_gate_plugin --rootdir ../../reference-05b159/backend -q -x `
  '../../reference-05b159/backend/tests/test_dashboard_b_index_cooperative_correctness.py::test_dashboard_mixed_permissions_and_tenants[current_month_mixed]' `
  --tb=short --junitxml=../../c315-one-case.xml
```

أُشير بالبيئة إلى `DASHBOARD_ADOPTION_ARM=runtime`، وملفي `reference-responses.json` و`production-read-baseline.json` المنزّلين من أثر CI، وخرج منفصل `c315-one-case-runtime.json`. استُخدم Mongo محلي مؤقت8.0.12 بمسمى replica `performancepr1` على `127.0.0.1:27473`، موافقًا شرط الاختبار الأصلي. لم يُتصل بمزود خارجي أو قاعدة إنتاج.

النتيجة: **فشل الحالة ذاتها عندrequest-0**، خروج1 خلال13.21 ثانية. وتطابقت سلسلة JSON الكاملة للأساسc315 مع سلسلة استجابة6d في CI، لا موضع المبلغ وحده؛ SHA-256 لكليهما:

```text
27d36430261f7b3096b3ead6b326070efdd139bf9d26c6484b8bf9f307b268be
```

هذا يثبت أن **هذه الحالة** تسبق تعديلات المهمة. لا يُعمم الإثبات التنفيذي على الحالات الـ39. كانت البيئة المحلية Windows11/Python3.13.15/PyMongo4.20.3 مقابل Linux/Python3.11/PyMongo4.18.1 في CI؛ FastAPI0.110.1 وMongo8.0.12 متطابقان. رغم اختلاف البيئة تطابقت الاستجابة الكاملة حرفيًا بعد قراءة خرج Windows بترميزهcp1256. بقي المرجع الذهبي دون تعديل؛ بصمته `9bd8ccd50f569e98e597d190bc45de812b504d4f7398b190c2dae8f04ac208d5`.

الأدلة المحلية المصطنعة محفوظة خارج المستودع في `C:/Users/amasi/.codex/checkpoints/amasi-ci-review-6d/`: الملف `BASELINE-PROOF.json` و`c315-one-case.xml` واللقطتان والأثران الخامان. لا تُنسخ JSON أو بيانات الاختبار إلى هذا المستودع. الحجم المقاس85,834,145 بايت، ضمن سقف300MiB. أُوقف Mongo المملوك للمهمة، PID2444، إيقافًا سليمًا بعد الاختبار. بقي Mongo المشترك PID35600 دون مساس، ولم تُحذف ملفات أو تُعد محاولة التنظيف المحجوبة سابقًا.

## حالة21baa63 عند إعداد التقرير

[عقود أماسي اللاحقة، job160678366681](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51968700303/job/160678366681) **نجحت400 حالة دون تجاوز خلال53.63 ثانية**. checkout الفعلي هو دمج PR الاصطناعي `9d31b830d4197472ac69a9ff6a9265ebf6b04208`، لا SHA الرأس حرفيًا؛ تحققت واجهة GitHub من تطابق شجرته مع21baa63: `66422d9035210634f59adfd2e32e54075aa075af`. نجحت كذلك فحوص MCP الثلاثة للمنتجات والقراءة العامة وGoogle في [run51968700407](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51968700407).

نجح [أمان الخادم على21، job160678366430](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51968700092/job/160678366430). كان أمان الواجهة واختبار الموظفين اللاحقان قيد التنفيذ وقت آخر قراءة؛ لا تُنقل لهما نتيجة6d بوصفها نتيجة21. استمرت بوابة لوحة البيانات في الفشل على21 في [job160678367148](https://github.com/AMASI-SA/AMASI-SA/actions/runs/51968700394/job/160678367148). تبقى متابعة الفحوص الجديدة وإجراءات الإصدار ومطابقة الإنتاج الحي مطلوبة.


## Source A4 reconciliation after production PR2573

Production advanced to14ff after the owner approved R1 publication and before any task merge. A new lineage starts from14ff; the source-only93-path delta from9263 toA3 was applied without intent changes. Existing production photos/labels are preserved. Native red2 exposed omitted metadata in the lean catalog; exact catalog/image inputs and child-variant projection removal restore both display and Salla query compatibility, without changing calculation, snapshot, receipt, authority or limit rules. Root4 and independent8 genuine Mongo cases passed with all source collections unchanged. Full catalog145211+bytes reduced to1516-or-less selected bytes; the actual MCP source projection passed16KiB.

Broader local test run:142passed,2failed. The two failures are the unchanged original Linux RSS cases on Windows (/proc/self/statm FileNotFoundError errno2); their complete AST equalsA3. They are not disabled or replaced: the original unfiltered native Ubuntu workflow must execute and pass both on the new immutable source. Old A3/B CI and artifact proofs remain historical and cannot certify this source. Fresh full CI, governed build and a new intent-only commit are required. No R2 retry/exposure or public-ID change is included.
