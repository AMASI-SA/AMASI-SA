# فشل بوابة أهلية المخزون على B036

الحالة: **قبول B الكامل محجوب**، مع بقاء نجاح جاهزية النشر الأصلي محفوظًا.
لم يُعدّل المصدر A371f أو التزام intent-only B036، ولم تُعد محاولة CI.

[الفحص53198851623/job164741111079](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53198851623/job/164741111079)
شغّل Mongo8.0.12 replica وstandalone معزولين على Linux/Python3.12.
النتيجة:7892 نجاحًا،97subtests ناجحة، فشل واحد، دون تخطي. الحالة الفاشلة هي
`test_real_mongo_owner_opt_in_serial_lease_and_single_atomic_result[long-uncheckpointed-source]`
في `backend/tests/test_operational_balance_automation_mongo.py:102`.
أعاد `automatic.tick()` النتيجة `failed` بدل `success`.

تحقق Root من artifact18426139109: SHA ZIP
`58d254ec9a3b736c26b05aeb55d2755ae3594a316553069f0f977f5adda4f3fc`،
وXML `a76aea399324b27b1b690b323bdbb62c7b7d24b5310356370f892569e36acc7d`.
عدد testcase nodes7893؛ رأس testsuite يحسب97subtests إضافية في7990.
السجل وXML يثبتان فشل assertion، ولا يعرضان `error_code` الراجع.

الاختبار يخفض مدة lease إلى0.5 ثانية وتجديدها إلى0.05 ثانية، ويُبقي قراءة
المصدر معلقة1.25 ثانية. هذا يجعل توقيت تجديد الحجز حدًا يستحق التشخيص؛
لا يثبت وحده أن الفشل عابر أو أن بيئة CI هي السبب. `run_owner()` يحول
عدة استثناءات إلى `failed`، لذلك لا تكفي قراءة النتيجة لإثبات lease loss.

الخطوة التالية تحليل مستقل للحراسة والتجديد، ثم تجربة محدودة بقاعدة Mongo
اختبار فعلية وأصل B دون تعديل. يُحفظ أي instrumented diagnostic منفصلًا
ولا يُنسب إلى نتيجة CI الأصلية. لا إعادة شاملة حتى يُحدد ما الذي ستثبته.

نجاح [Release Readiness53198851640](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53198851640)
و[المخزون53198851816](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53198851816)
و[العمليات53198851581](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53198851581)
لا يلغي هذه البوابة الفاشلة. نتيجة A السابقة7893+97 ناجحة تبقى دليلًا على A.
آخر rollup لـB هو72pass/1fail/6conditional skips، دون pending.

لم يحدث merge أو نشر أو تغيير `/app` أو lease مشترك أو flag أو رصيد.
