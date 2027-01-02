# تنسيق نافذة2721 وعودة Code — 2027-01-02 UTC

تفويض المالك الحالي هو استلام النافذة بالتنسيق، ثم دمج ونشر2721 بعد
بواباته الأصلية، ومطابقة13 وعرض التصحيحات للاعتماد. لا يجيز تعديل
الأرصدة أو تفعيل المحرك أو ERP posting أو اعتماد وقت القطع.

## أصل تسليم الدور

أعاد المرصد نافذته إلى المنسق المالي وألغى أولوية الانتظار المستمرة في
[الأصل8307656456](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307656456).
حالة المصدر هناك `WINDOW_RETURNED/INDEPENDENT_WORK_CONTINUES`، دون
B أو lease أو merge أو نشر معلق. هذه إعادة إلى المنسق، وليست تسليمًا
مباشرًا إلى2721 أو إثباتًا لحالة الحارس الآن.

ثُبت أن متسلّم Marketplace الحالي مختلف عن المحادثة القديمة؛ مصدره
Draft2717/A=a2871a7ff3ce2212ed5783c6225cb59bd51ef001 على891e، وتوثيقه
[8291683807](https://github.com/AMASI-SA/AMASI-SA/issues/2677#issuecomment-8291683807).
استلام المهمة وطلب الدور لا يثبتان استلام نافذة. أوضح الطرف القديم أنه
لا يملك نافذة أوlease في
[8307790698](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307790698).

وصل إخلاء Marketplace الصريح في
[8307822092](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307822092)،
ثم سمّى المنسق المالي محادثة المخزون مستلمًا تاليًا وأحال الدور إليها
في [8307880965](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307880965).
قرأ الناشر الأصلين وسجل ACK الاستلام في
[8308006144](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8308006144).
اكتمل تسليم الترتيب؛ لا انتظارB للقنوات أو حجز من المالية2725. لا يثبت
هذا غياب نشر آخر أو إغلاق2714 أو خلو الحارس وقت التنفيذ. تبقى هذه
القراءات وبوابات الناشر الحية مطلوبة، دون إعادة تحقق قديم مكتمل.

## فحص Code الحالي

كانت صفحة Code نائمة بعد انقطاع الاتصال. استُخدم رابط Wake up servers
الأصلي مرة، ثم اكتملت عودة المحرر في Chrome الرسمي. لم يُستخدم CDP
يدوي أو تغيير حماية المتصفح أو تثبيت أو شراء رصيد.

نُفذ `python scripts/production_release_guard.py status` من/app للقراءة
فقط؛ ظهرت `{"active": false}` والعلامة
`MZ2703_20270102_STATUS_EXIT=0`. ثم أعطى فحص الهوية الأصلي:

| البيان | النتيجة |
| --- | --- |
| وقت خادم Code | `2027-01-02T13:31:43Z` |
| الفرع | `hotfix/prod-snap-meta-final` |
| HEAD | `891e2c579bbd1742b97c791d422524b0824c9ffa` |
| tracked files | نظيفة؛ porcelain بلا صفوف |
| guard SHA256 | `4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a` |
| exit marker | `MZ2703_20270102_IDENTITY_EXIT=0` |

هذا دليل AX من الطرفية الحالية، وليس ملفات stdout/stderr منفصلة، ولا
handoff أو هوية Deployment M أو ضمانًا لاستمرار inactive. لم يُنفذ
fetch أو تحديث المصدر أو rehearsal أو prepare أو prepublish أو verify
أو merge أو publish ضمن هذا الفحص. فحص00:03 السابق محفوظ كتاريخ مستقل.

### بوابات لاحقة وتجربة الحزمة

فحص الناشر اللاحق عند13:41:25Z نفذ fresh fetch من/app بخروج0؛
HEAD=origin=891e، وremote task=B b6f5f03d، والفرع صحيح والمتتبع نظيف.
أُعيد status مباشرة قبل التجربة وأظهر inactive بخروج0. المنصة تعرض
آخر100th publish منذ16ساعة، ولا Publishing ظاهرًا؛ ليست هذه ملاحظة
نجاح إصدار جديد.

قُرئ Owner GET الأصلي للمراجعة مرة:318صفًا، `truncated=false`، منها
283succeeded و35needs_review، و0running/queued/reference_queued.
هذا نطاق review_reference فقط، وليس إثبات خلو كل الأعمال والأقفال.
GET المجدول الأصلي أعاد idle/complete، وآخر إتمام12:41:35.353Z والموعد
التالي14:41:35.353Z. لم يُستدع POST أو تشغيل/إيقاف/إعادة إرسال.

لاستكمال التحقق مع حفظ/app، جُهز clean clone منفصل داخل المضيف من
Git القائم، وثُبت HEAD=B وشجرته04bf9325 حرفيًا. بدأت تجربة `yarn build`
الأصلية عبر dispatcher/adapter عند13:45:01.082513Z، بعد إزالة مؤشرات
GitHub Actions الثلاثة من بيئة العملية فقط وربط client origin المعتمد
وPYTHONDONTWRITEBYTECODE. مخرجات stdout/stderr وlaunch/result/exit
منفصلة في الحزمة الخاصة. لم تنته التجربة عند هذا checkpoint، ولا
يُسمى بدء التشغيل قبولًا. لا lease أثناء البناء، ولا تغییر مصدر/app.

أصبح2721 ready-for-review على الرأس B نفسه. أي فحوص يطلقها حدث
ready_for_review آليًا تُسجل منفصلة؛ لم نطلب rerun يدويًا. مرجع إغلاق
2714 ما زال غير مسترجع: البحث المقيد بالأسماء وبـRG713304 في أدلة
verify/status/summary/result/manifest ضمن المجلدات المفحوصة لم يطابق
ملفًا. لا أرشيف إغلاق تلقائيًا في الحارس. طُلب من المنسق ربط الأصل
الموجود أو تحديد ناشره، دون إعادةverify أو ادعاء أن health قديمة تغني
عن الأصل. بقية فحوص الناشر المستقلة تتقدم.

### نتيجة التجربة الأصلية

اكتمل adapter عند13:46:26.562382Z بخروج0. ثم نجح `verify_frontend_build`
و`verify-packages` بخروج0 لكل منهما، دون إعادة build. نُزلت الأصول من
Code إلى الحفظ الخاص المحلي عبر قائمة Download الأصلية. تحقق Root من
ZIP/CRC وكل23ملفًا في manifest ومن intent بايتًا وهوية A/RG وناتج
الواجهة مقابل النية. لا تُنسب هذه التجربة إلى/app محدث أو إلى M منشور.

| دليل | SHA256 |
| --- | --- |
| ZIP الأصلية،1068674بايت | `93d7626453d963a49bba5ae4e633c9867a4fa533a9371de9b3caf8488866a7e0` |
| manifest23 | `9b3f8313d9e02f70b018c04966163e599b9c8c91bd53ccfbc209a34c100df6ee` |
| مراجعة Root للأصول | `61ca19f8aa1ca7bb30403846f86a48448685f4919662e7f27363ee3f02135cb6` |

أصل الحزم يثبت Backend1817ملفًا، isolated/health verified دونGit أو
Frontendشقيق، وFrontend1923ملفًا مع isolated runtime artifact verified
وعقدMIME JSON. هذان تعدادا جذرَي الحزمة، لا تعداد الملفات المولدة وحدها.
بقيت الشيفرة والنية المراجعتان كما هما. انتهت فحوص ready_for_review
الآلية الإضافية5SUCCESS/4conditionalSKIP؛ تبقى فحوصB الأصلية73/6
مستقلة ولا تجمع نتائج الاختبارات أو تعاد تسميتها.

### الدمج وتحديث مساحة النشر

اجتازت البوابات الأصلية من/app عند13:55:21Z: inactive/exit0 وfreshfetch0
وHEAD=origin891e وفرع الإنتاج والمتتبع نظيف. دُمج2721 عبر GitHub merge
مع expected_head=B؛ نتج M_git=e9316b0aee1935f91fd6f404b24fdfd23a373450،
والأبوان891e وB، والشجرة04bf9325 مطابقة B حرفيًا. لاsquash أوrebase.
وُثق التقدم في
[8308458118](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8308458118).

قبل تغيير/app حُفظ status الأصلي وfetch وexit منفصلة؛ inactive وHEAD891e
وorigin=M وفرع صحيح ومتتبع نظيف. حُفظت قائمتا untracked وignored
خصوصيًا، ثم نجح `git merge --ff-only --no-overwrite-ignore` بخروج0،
وHEAD=M والشجرة مطابقةB والمتتبع نظيف. لاreset أوclean أوإخلاء حارس.

أُعيد status قبل build وأظهر inactive. حُفظت المسارات المولدة الأربعة
التي يزيلها adapter عادة بنقلها داخل/app/.release-preserved إلى مجلد
فريد خاص، دون حذف؛ بقيت الملفات الأخرى. بدأت التجربة الأصلية من
/app/frontend علىM، مع stdout/stderr/launch/result/exit منفصلة. لم
يُنشأ lease أو يُضغط Republish حتى هذا checkpoint.

تغيّر أصل Git وcheckout مساحة النشر؛ لم يُنشر runtime جديد بعد، ولا
تُسمى M_git هوية runtime مؤكدة. لم تتغير أعلام أو أرصدة أوERP أوT.
نجاح clone السابق لا يحل محل بوابات/app وprepare/prepublish والقبول
بعد النشر. مرجع إغلاق2714 التاريخي غير المسترجع لا يُدعى مكتملاً أو
يعاد verify نيابة عن مالكه؛ يجري التحقق من إصدار2721 ببواباته الجديدة.

### رفض التجربة الأولى من/app

بدأت عند14:00:10.963848Z وانتهت بخروج1؛ رفض adapter المصدر برسالة
`Backend runtime source contains prepackaged bytecode: __pycache__`.
لم ينشأ lease ولم يبدأ نشر. تحذير غياب release_identity قبل توليده
منفصل عن سبب الرفض، ولا يُحسب قبولًا. ملفات المحاولة الأولى محفوظة
stdout/stderr/launch/result/exit ولا تُستبدل بمحاولة لاحقة.

الإجراء التالي هو الأسلوب القائم لحفظ bytecode مولد غير متتبع خارج
جذور الحزمة، بعد فحص نطاقه وهويته وحفظه دون حذف، ثم إعادة محاولة/app
معللة بهذا الفشل. تُعطل كتابة bytecode لعمليات المشغل فقط دون تغيير
بيئة الخدمة أو الحارس أو قبول ملف كان مرفوضًا. يظل مصدرM والنية كماهما.

## المرشح والقراءة التالية

مرشح2721 المأذون ثابت: A=e2f3a4327c7e1b946d2ba62e860f427bb6fd03b0،
B=b6f5f03d291e5945dddb14af48368bc269448a41،
tree04bf9325e5c17bb4d7dbc5233b3c09e9d19dc650. لم تتغير الشيفرة أو
reader887d أو wire dbaa، ولم تُعد الاختبارات المقبولة.

عند تسليم النافذة يلزم fresh-origin وحالة /app والحارس والعمل المجدول
ثم بواباتv5 الفعلية. إن تقدم أصل الإنتاج قبل الدور، تُراجع ضرورة
إعادة التأهيل ولا يُنسب قبول أو intent قديم إلى مصدر آخر. لا يُعد
خلو الحارس إذنًا لمسابقة ناشر آخر.

بعد نشر موثق فقط توجد قناتان أصليتان منفصلتان:

1. Owner GET القائم
   `/api/inventory-v2/stocktakes/movements?handoff=pilot13&originals=true`
   مركب دون علم ERP، ويستعمل `read_handoff` والتحقق من المالك. وجوده في
   الكود لا يثبت صلاحية جلسة Chrome الحالية. لا ننقل JWT أو نختلق سياقًا.
2. POST الموقّع `/api/internal/erp/inventory-pilot13` يتطلب علم القراءة
   `MEZAN_ERP_INVENTORY_SOURCE_ENABLED=1` عند تركيب Backend. لا يوجد
   hot-toggle في B. تطبيق إعداد Emergent قد يحتاج إعادة بدء أو نشرًا؛
   ذلك غير مثبت من الكود، ويُتحقق من آليته الأصلية قبل الفعل. لا نُفعّل
   ERP الأساسي أو ننشئ مفتاحًا أو نوسّع النطاق لهذا الغرض.

تبقى أعلام intake وSalla observation وexchange-link متوقفة، والقراءة
الثابتة13 تفويض مستقل بعد تحقق النشر. لا يعادل Owner GET غلاف HMAC.
تُحفظ الأصول الحديثة بفهرس manifest وبصمات وحدود coverage وهوية المصدر
المستقلة A/RG/M، ثم تُربط الحركات والحجوزات والتكاليف بالهويات الأصلية.
لا تحل ملاحظة UI أو لقطة12:35 التاريخية محلها.

خطة التصحيح القائمة تبقى معاينة فقط: `approved_delta=null`،
`execution_authorized=false`. لا يُحرر حجز قديم أو يُعدل فرق سلة أو
تُكرر حركة مورد قبل دليل الأصل وقرار الاعتماد الخاص بها.
