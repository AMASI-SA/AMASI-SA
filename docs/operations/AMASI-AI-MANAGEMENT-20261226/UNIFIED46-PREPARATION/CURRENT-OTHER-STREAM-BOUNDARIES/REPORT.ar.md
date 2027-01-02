# حدود المسارات الحالية مقابل المصدر المالي الموحد

فحص قراءة فقط للبيانات والأجسام الأصلية، وآخر تثبيت للرؤوس من GitHub في **2027-01-02 00:41:41 UTC**. أصل الإنتاج عند اللقطة: `891e2c579bbd1742b97c791d422524b0824c9ffa`. لا يمنح هذا التقرير قبول CI أو نشر أو صلاحية نافذة مشتركة.

| المسار | الطلب الحالي | Source A | الرأس الحالي B | مسارات A / B |
|---|---|---|---|---|
| الموحد | [#2725](https://github.com/AMASI-SA/AMASI-SA/pull/2725) | `64f6fb2d5497dc67c2256563dca6d1cabff2aa2d` | لم يوجد B في اللقطة | 46 / 47 لاحقًا |
| المخزون | [#2721](https://github.com/AMASI-SA/AMASI-SA/pull/2721) | `e2f3a4327c7e1b946d2ba62e860f427bb6fd03b0` | `b6f5f03d291e5945dddb14af48368bc269448a41` | 64 / 65 |
| Hover | [#2723](https://github.com/AMASI-SA/AMASI-SA/pull/2723) | `169a1ad24c903ddd7d74f7fa8de3339b83127b1c` | `e768a242eef5f37da224ebbec694794b964736c2` | 11 / 12 |

[#2722](https://github.com/AMASI-SA/AMASI-SA/pull/2722) مغلق دون دمج ومستبدل بـ#2723. ثُبتت الأجسام وintent الفعليان؛ نص وصف الطلب وحده ليس دليل الرأس الحالي.

## حدود الملفات والتسلسل

تقاطعات مسارات Source الثلاثة، زوجيًا، **فارغة**. مسارا المخزون وHover لا يغيران الملفات المشتركة التسعة التي يكتبها Root وحده؛ قائمتهما الكاملة وبصمات الأجسام في JSON المرفق. هذا يثبت غياب تداخل المسارات في هذه اللقطة، ولا يثبت توافقًا منفذًا.

كل تقاطع بين نسختي B الحاليتين أو B الموحد اللاحقة يقتصر على `release/release-intent-v5.json`. لكل B مصدر ومحتوى intent وRG مستقلان. لا يحفظ اختيار إحدى نسختي الملف هوية المصدرين. إذا تقدم الإنتاج قبل دور أي مسار، يلزمه تأهيل على الأصل الفعلي الجديد وبناء وintent وفحوص جديدة؛ لا تُنقل نتائج الأصل القديم. لا يوصي التقرير بدمج رأسي المخزون وHover ضمن الدفعة الموحدة الحالية.

## القراءة الدلالية المحدودة

- **التكلفة المجمدة والحجز:** أجسام `order_cost_authority.py` و`bundle_reporting_cost.py` متطابقة بايتًا بين المصدرين الموحد والمخزون. كتّاب المخزون يحملون `reporting_cost_snapshots` والتعريفات المجمدة السابقة؛ الربط بالدليل الأول والهوية والخيارات والكمية باقٍ. إثبات تكلفة actual يشترط الاستهلاك الكامل، والحجز وحده لا يثبت تكلفة فعلية أو أهلية تأكيد مالي. لم تُنفذ إعادة حجز أو ترحيل أو فحص DB. [كاتب المخزون](https://github.com/AMASI-SA/AMASI-SA/blob/e2f3a4327c7e1b946d2ba62e860f427bb6fd03b0/backend/fulfillment_v2_routes.py#L1907)، [سلطة التكلفة](https://github.com/AMASI-SA/AMASI-SA/blob/64f6fb2d5497dc67c2256563dca6d1cabff2aa2d/backend/order_cost_authority.py#L534).
- **حدود المقاييس:** Hover يستدعي `current_profitability_estimate=True`، والـMCP الموحد يستدعي `False` ويطبق أهلية cohort وتعارض الحالات. مساعدا ربحية Hover ونطاقه لم يتغيرا عن J891e. فرق التقدير والتأكيد ملاحظة عقد ساكنة، وليس انحدارًا ماليًا مثبتًا من هذه الدفعة. [Hover](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/backend/order_engine/campaign_hover_profit.py#L177)، [MCP](https://github.com/AMASI-SA/AMASI-SA/blob/64f6fb2d5497dc67c2256563dca6d1cabff2aa2d/backend/mezan_mcp/ads_decision_sources.py#L420).
- **`pending_refund_amount` والحالات:** الموحد يقرأ الحقل ويمنع تأكيد الربح عند وجود رد معلق. إسقاط Hover لا يحتويه، وحارس تعديله يقرأ الإلغاء/الاسترداد وحقول الرد الفعلي. قد تختلف معاملة طلب مكتمل التكلفة قيد المراجعة أو الرد المعلق بين المقياسين. لم يُثبت أثر رقمي أو فشل منفذ، ولم يُنشأ إصلاح أو fixture. إذا أريد توحيد دلالة الربح المؤكد لاحقًا فهذه نقطة قرار لمالكي المسارين. [حارس الموحد](https://github.com/AMASI-SA/AMASI-SA/blob/64f6fb2d5497dc67c2256563dca6d1cabff2aa2d/backend/mezan_mcp/ads_decision_profit.py#L234)، [حقول Hover](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/backend/order_engine/campaign_hover_profit.py#L17).
- **cohort الإعلان:** أبناء الإعلان مجموعات فرعية للحملة، بهوية إعلان موثقة أو تطابق محتوى وحيد ضمن الكتالوج المقيد. غير المنسوب يبقى في `campaign_only_orders`؛ إنفاق الإعلان يأتي من حقائقه ولا يقسم إنفاق الحملة. الأرقام الأب والابن غير قابلة للجمع كفئات مستقلة. لا تحقق حي للإنفاق أو العضوية. [الجسم الحالي](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/backend/order_engine/campaign_hover_ads.py#L81).

## ما تعرضه بطاقة Hover بحسب الجسم

سطر **«صافي ربح الإعلان»** يعرض `ad.net_profit_sar` إذا كان متاحًا ويلحق المبلغ دائمًا بـ**« · تقديري»**؛ وإلا يعرض **«غير مكتمل»**. المال المحدود عدديًا يُنسق إلى منزلتين عشريتين ثم **ر.س**. سطر الحملة **«صافي الأرباح»** يعرض `report.net_profit_sar` عند اكتمال شروطه؛ وصف «تقديري» فيه مشروط بأعلام provisional/تغطية الإنفاق، وإلا قد يعرض «ناقص التكلفة» أو «غير مكتمل». لم يُرصد مبلغ عميل فعلي أو شاشة معروضة في هذه المراجعة. [التنسيق](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/frontend/src/components/CampaignHoverBadge.jsx#L6)، [الحملة](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/frontend/src/components/CampaignHoverBadge.jsx#L88)، [الإعلان](https://github.com/AMASI-SA/AMASI-SA/blob/169a1ad24c903ddd7d74f7fa8de3339b83127b1c/frontend/src/components/CampaignHoverBadge.jsx#L177).

## الدليل وحدوده

اجتازت اختبارات اتساق البيانات الإحدى عشرة في JSON القراءة؛ هي مقارنات هوية/مسارات/أجسام فقط. لا اختبارات Source أو helper أو loader أو CI أو App أو حارس أو اتصال مالي/إعلاني حي، ولا تعديل مصدر أو refs/index أو كتابة GitHub أو مراسلة محادثات. لم يُثبت أي انحدار منفذ. Root يبقي المصدر الموحد مستقلًا عن هذين الرأسين في الدفعة الحالية.

- التقرير التفصيلي: `CURRENT-OTHER-STREAM-BOUNDARIES.sanitized.json`، SHA256 `718b00defef7a52cece47e0bc8bf9bc3adcda2f3e5a668c838656b0ac8c348b9`.
- `MANIFEST.json` يربط أسماء الملفات وأحجامها وبصماتها؛ `SHA256SUMS.txt` يربط الحزمة والـmanifest.