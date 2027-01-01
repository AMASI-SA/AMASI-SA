# وصفة تحقق بعد النشر — A4db4 / Ba19 / RG66bb

**خطة قراءة فقط، غير منفذة وغير معتمدة للنشر.** لم تُستدعَ أي أداة ميزان أثناء إعدادها. مخططات المدخلات المتاحة محفوظة في AVAILABLE-TOOL-DECLARATIONS-01.json؛ مخطط الخرج عام، فلا تُخترع حقول أو قيم غير ظاهرة في الرد.

| الهوية المطلوبة | القيمة |
| --- | --- |
| runtime Source A | `4db4ad270b273a0df12ea8aefa06e7f1e630e003` |
| reviewed B | `a19fe68b564dc4725951ddbe696b5b4968e0bb0b` |
| RG | `rg5-66bb6a4a01c5ff08f5f1044bded20abcffb5a4ef78d179320ef0afb7011a5926` |
| Source base J | `0e42e04bd29ebad2734d4fc8abedffa865045391` |

## بوابة البدء والتوقف

ابدأ فقط بعد تسليم Root أدلة اعتماد هذه النسخة، وDeployment Succeeded الأحدث، والتحقق الأصلي الثلاثي للهوية المحضّرة، وحالة الحارس الأصلي inactive وانتهاء العمل المشترك. خذ هوية Production المحضّرة من إيصال Root؛ قد تكون merge M، فلا تفترض مساواتها لـB أو تخترع SHA لها. هذه الوصفة لا تشغّل Code/App أو الحارس، ولا تستنتج خلوّه من health.

غياب أي دليل أو اختلاف الأصل/الهوية أو عملية نشر/حجز متعارضة يوقف العمل قبل القراءة. بعد البدء، drift أو رفض أو مهلة أو رد ناقص يوقف الجولة مع حفظ الأصل. لا refresh/recalculate/demand/retry تشغيلي أو آلي/worker/ad activation، ولا كتابة مالية/provider/DB/Git.

## المسار المالي عبر أدوات ChatGPT المتصلة

1. اقرأ `mezan_finance_manifest({})` واحفظ الغلاف الأصلي والتوقيت والبصمة خاصًا. افحص الهوية الجارية المتحققة: Source A وRG أعلاه وprotocol 5. غياب دليل الهوية يعني unknown ويمنع نسبة الأداة للإصدار. مخطط الأداة وحده لا يثبت الوصول للخدمة المنشورة. `mezan_get_system_status(hours=1)` اختياري بعد البوابة، ولا يثبت نشرًا أو حارسًا.
2. اقرأ `mezan_finance_balances(section="status")`. خذ **R_BAL من source_revision الحالي**، لا من19336 التاريخية. احفظ snapshot_revision وcurrent_for_revision وsnapshot_content_sha256 وgeneration وsource_as_of ونطاق التغطية كما عادت. غياب مراجعة/بصمة لازمة أو عدم current-for-revision يمنع ادعاء اكتمال الصفحات؛ لا تُنشئ snapshot لتجاوزه.
3. اقرأ summaries ثم parties باستعمال `expected_revision=R_BAL, limit=50, offset=0`. لكل صفحة: نفس المراجعة الملتزم بها وبصمة snapshot وgeneration؛ عدد الصفوف≤50؛ offset الطلب يساوي موضع الاستمرار السابق؛ next_offset يتقدم بعدد الصفوف الفعلي بلا تداخل أو قفز. افحص خصوصيًا تكرار تركيب نوع الطرف/alias الثابت/العملة، دون نشر أسماء أو aliases أو مبالغ أو job keys.
4. إن عاد next_offset=50 فاقرأ parties عند offset=50 بنفس R_BAL وlimit=50. واصل فقط وفق الاستمرار الحقيقي وميزانية قراءة محددة مسبقًا، ضمن offset≤100000. النهاية ليست صفحة قصيرة وحدها: يلزم terminal حقيقي/next_offset=null متسق مع metadata والعدد المعلن إن كان معلومًا. صفحة فارغة مع استمرار أو بصمة مختلفة أو نفاد الميزانية تعني توقفًا وتغطية جزئية. **99 و50+49 baseline تاريخي، وليست أهداف قبول ثابتة.** احفظ terminal وoffset/عدد الصفحة الأخيرة والعدد الفريد المشاهد؛ لا تجمع summaries وparties كمجموع واحد.
5. اختم بقراءة status أخرى وثبّت بقاء R_BAL وبصمة snapshot نفسها. التغيّر يبطل جمع الصفحات للجولة؛ أبلغ Root دون تبديل المراجعة وسطها أو إعادة آلية. terminal لا يلغي حدود data_complete/financial_coverage_complete/source_as_of/native_read_scope.

## الرسوم ومصدر التصدير وphase

احفظ القيم الحالية الفعلية لحالة native_charge_export وoutcome وsource_revision وهوية producer ومواعيد المحاولة/النهاية وproof_scope، مع إبقاء generation/job keys خاصة. إن أعيد phase/controller phase فاحفظ قيمته ومصدره؛ إن غاب فهو **unknown**. لا تعادل completed_at بنجاح الرسوم، ولا completed_canonical_native_report باكتمال رسوم الدفع والشحن، ولا ready balances بربح صافٍ معلوم.

للتدقيق المخزن الاختياري ضمن الميزانية: مراجعة `mezan_finance_records` تأتي **من manifest**، وليست R_BAL مفترضة؛ استعمل section=provider_fees أو saved_balance_report وexpected_revision=R_RECORDS وlimit=50. افحص native_read_scope/projection omissions. للجذور المتدفقة اتبع next_cursor بنفس المراجعة والقسم **دون offset**؛ قد يكون next_offset=null مع استمرار cursor، وتظل الكمية unknown حتى terminal، حتى بعد100000. لغير المتدفق اتبع next_offset ضمن حد الأداة. صفحة واحدة ليست دفترًا كاملًا؛ hash الجذور المختارة ليس تغطية مالية شاملة.

## المخزون مستقل

بعد البوابة نفسها اقرأ `mezan_inventory_snapshot(section="status")` ثم items باستعمال `expected_generation=G, limit=50, offset=0`؛ G من الرد الحالي. اتبع pagination ضمن offset≤20000 وميزانية مستقلة، وأوقف الجمع عند تغير G. هذه observation مستقلة عن R_BAL/R_RECORDS وعن freshness الحي. null بالكلفة/الإتاحة يعني غير مثبت، لا صفرًا؛ كلفة الافتتاح المعلنة ليست تقييم مخزون محاسبيًا موثوقًا. لا بناء snapshot أو ERP transfer.

## الزمن وحدود baseline186

لكل استدعاء سجّل UTC البداية والنهاية ومدة monotonic حول الاستدعاء الكامل؛ مدة الخادم إن عادت حقل مستقل. زمن الأداة يشمل ChatGPT/connector/network ومعالجة الرد، وليس زمن HTTP الخادم وحده. احفظ أول قراءة دون إعادتها لتحسين الرقم، وافصل المدد المفردة عن traversal وعدد الصفحات وحجم الرد ونطاقه؛ cold/warm يظل unknown إن لم يُرصد. **أقل من ثانيتين غير مثبت**؛ مدد fixtures/CI أو attempted_at→completed_at ليست أداء إنتاج.

إن لم تتوفر ساعة monotonic عند المنفذ، فسجّل عدم توفرها. يمكن إرفاق فارق UTC أو زمن الأداة بوصفه قياسًا آخر بحدوده، دون تسميته monotonic أو زمن الخادم أو إثبات SLA.

المحتوى المحلي الوحيد المقروء: CHATGPT-READONLY-PREFLIGHT-186/QUALIFIED-READBACK.json، SHA256 `45b160fa19b847945360ca4d8f0f0fe959e2940b726d34c709ddefb2bd2c7ea0`. هو A2e81/RG62839 قديم: مراجعة19336، summaries4، parties99 على50+49 مع terminal وبصمة واحدة؛ data_complete=false وfinancial_coverage_complete=false؛ تصدير الرسوم blocked/native_charge_export_fee_work_capacity، وproof_scope=saved_publication_only_not_payment_shipping_completeness. phase للملاحظة السابقة لم يُثبت ولا يُعاد بناؤه. **لا تُنسب اللقطة إلى A4 ولو قرأتها خدمة تعمل لاحقًا على A4؛ افصل هوية الخدمة عن producer للمادة المخزنة.**

التسليم التالي: أغلفة وبصمات خاصة، هوية الخدمة/producer، مراجعات وبصمات الصفحات وterminal والعدّ الفعلي، coverage/unknown/phase، المخزون منفصلًا، وجدول مدد مؤهل. نجاح سطح القراءة لا يعتمد ربحًا صافياً أو اكتمال رسوم أو هدف زمن أو نشرًا تلقائيًا.
