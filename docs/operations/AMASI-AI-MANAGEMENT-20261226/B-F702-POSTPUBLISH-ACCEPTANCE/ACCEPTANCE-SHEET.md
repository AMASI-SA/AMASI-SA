# ورقة قبول مالية بعد النشر — f702 / #2584

الحالة: **خطة قبول لم تُنفّذ**. هذه الورقة تخص المصدر A `46f94cef0a1730ac61417a4048691903a2a37e36` وشجرة `8db6ba16d3812810b69364da4b0ddb60038a7bcb`، وB `f70296abc63f079f71953609988979cf058038f7` بشجرة `645a3fb1ba3eecf6e001738466a93023f0b87b7d`، وruntime `rg5-b1a3871aa60ad6ca54ac0fdd84bfd4e859aa6bc1999e459295aa653ac5e53474`. نية B الخام SHA256 `a785b7bef18f0378bae610b32244f9328511bb928ce7d9374360d3389c944b4a`. لا تتناول R11 أو B708، ولا تمنح موافقة نشر أو تنفيذ مالي/إعلاني.

## 1. بوابة البدء

1. يُسجل القائد موافقة فعلية على هذه النسخة بعينها، ويحافظ على شروط الأصل والمراجعة الإنتاجية والـlease الأصلية. أي تغير للمصدر/النية/الشجرة/الأصل يتطلب إعادة المطابقة قبل المتابعة.
2. يُسجل ظهور **Deployment Succeeded** الأحدث، ثم نجاح الأمر الأصلي `python scripts/production_release_guard.py verify --url https://mezansalla.com` بثلاث محاولاته الداخلية المتتالية. المصدر المتوقع A46 وruntime أعلاه؛ deployment SHA قد يكون B أو merge مطابقًا لشجرته وفق الحارس. يلزم تطابق الهوية وcritical hashes وFrontend وJSON/MIME، بما فيه `/build-meta.json` الأصلي ومعامل كسر التخزين. لا تُستنتج هوية الإنتاج من HEAD في Code، ولا تُشترط مساواة وقت الإقلاع بين replicas.
3. بعد هذه البوابة فقط يبدأ القبول المخوّل أدناه بهوية المالك الأصلية. لا تفعيل flags أو منح صلاحيات أو هوية مصطنعة للحصول على نتيجة. راجع [AGENTS عند A46](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/AGENTS.md#L144).

## 2. كتالوج ChatGPT ومدخلات القراءة

يثبت المصدر **4 أدوات لقطة/سجل + 8 أدوات ربحية/قرار**. ظهورها في الشفرة أو كتالوج عام لا يثبت ظهورها في اتصال ChatGPT المخزّن. تُسجل الأسماء الموجودة فعليًا ونجاح الاستدعاء بهوية المالك؛ تبقى الأسماء المفقودة عائق وصول مستقلًا. التسجيل يتطلب `MEZAN_MCP_FINANCE_READ_ENABLED`، وللقطة المخزون `MEZAN_MCP_INVENTORY_READ_ENABLED`، مع OAuth والنطاق المالي `mezan:finance:read` والنطاق الأساسي والربط الأصلي للمالك. هذه شروط تُفحص، وليست تعليمات لتغيير إعدادات.

| الأداة | أصغر قراءة/ربط عملي |
|---|---|
| `mezan_finance_manifest` | `{}`؛ استخرج `revision` وحدود `native_read_scope`. |
| `mezan_finance_balances` | `{"section":"status"}`؛ ثم `parties` أو `summaries` مع `expected_revision=R` و`limit=1` أو صفحة حتى50. `R=status.source_revision`. |
| `mezan_finance_records` | `section="obligations"`, `expected_revision=R` من manifest، `limit=1`. الأقسام الفعلية في ملف عقد الأدوات المرفق. |
| `mezan_inventory_snapshot` | `{"section":"status"}`؛ ثم `section="items"`, `expected_generation=I` من `snapshot_generation`, `limit=1`. |
| `mezan_order_profitability` | `order_number` الفعلي لطلب محفوظ؛ ليس `order_id` ولا رقمًا مخمّنًا. |
| `mezan_product_profitability` | `{"sku":"AMS10011","limit":5}`؛ كرر لكل SKU، وحدد الفترة P عند المقارنة. |
| `mezan_business_profitability` | `{}` لليوم الافتراضي، أو الفترة P نفسها. |
| `mezan_campaign_profitability` | `{"limit":2}`، أو P مع مرشحات منصة/حملة محفوظة معروفة. |
| `mezan_inventory_availability` | `{"sku":"AMS10011","limit":5}`؛ أضف product/variant المثبتين فقط للمقارنة الدقيقة. |
| `mezan_ads_budget_monitor` | `{}`؛ تشخيص إنفاق محفوظ وتنبيهات فقط. |
| `mezan_ads_decision_dashboard` | `{"limit":2}`، ومع P عند المقارنة. |
| `mezan_ai_executive_dashboard` | `{"limit":2}`، ومع P عند المقارنة. |

P تعني `period="custom", from_date=D0, to_date=D1`، بعد اختيار D0/D1 من تواريخ الطلبات المحفوظة الفعلية. الأيام شاملة وفق الرياض. المدخلات الافتراضية أعلاه صحيحة للقراءة السريعة، لكنها لا تثبت تاريخًا لم تطلبه. لا يُفسّر غياب مبيعات داخل الفترة على أنه غياب المنتج أو تكلفة صفرية. `limit` لأدوات القرار ≤25؛ سجل/أرصدة ≤50. قيم المعرفات ومنها SKU `"201"` نصوص.

يُشترط رد JSON صالح مع `read_only=true`، وفصل `null` والفجوات عن الأصفار المثبتة. إذا أعاد الوسيط النص و`structuredContent` كليهما، يُقارن JSON المفكوك بينهما. تاريخ الكتالوج يكون ISO صالحًا أو null، دون بيانات عميل. خطأ InternalError في مسار منتج بلا طلبات مطابقة عطل قراءة يُسجل؛ لا يُعالج بإدخال طلب أو تكلفة.

المراجع: [كتالوج4](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/mezan_mcp/finance_read.py#L109)، [كتالوج8](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/mezan_mcp/ads_decision_read.py#L24)، [لقطة المخزون](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/mezan_mcp/inventory_read.py#L50).

## 3. إثبات المصدر والمنتج والجيل

تعامل مع **R المراجعة المالية، G جيل التقرير المالي، I جيل ملاحظة المخزون** كقيم مختلفة. لا تثبت أي منها الأخرى.

| الطبقة | معيار القبول وما يسجل |
|---|---|
| قراءة المصدر | manifest وstatus على R فعلية دون تعارض؛ release يطابق A46/runtime المقصودين. لا تستخدم18826 أو عدد97 طرفًا كشرط؛ هما مشاهدتان تاريخيتان فقط. |
| لقطة الأرصدة | `update_state="ready"`, `current_for_revision=true`, `snapshot_revision=source_revision=R`، و`snapshot_release_id=RG5`، و`producer_source_sha=A46`. سجل `source_as_of`, `updated_at`, completeness/issues وcontent hash عند الصفحات. `data_complete` يصف الدليل المحفوظ لا مزودًا حيًا. |
| علامة التصدير المالي | G نص lowerhex32 و`native_export_basis="completed_canonical_native_report"`. المصدر لا يعرض الزوج إلا عند current + منتج SHA/RG مطابق + raw build_metrics قاموس فارغ صراحة. SHA محفوظ وحده قد يخص لقطة stale؛ G أو status ready وحدهما ليسا إثبات job/charge أو اكتمال مالي. |
| التقرير الأصلي | بعد البوابة، افتح ملخص المالك الأصلي `/operational-balances/financial-position?view=summary`. الواجهة تستعمل GET `/api/operational-balances/workspace/report?view=summary` عبر مسار demand الأصلي. عند ready سجل `snapshot` (revision/as_of/started_at/generated_at) و`read_diagnostics_ref.key/generation` إن ظهرا. المستخدم/الصفحة والنطاقات الأصلية تبقى مطبقة. |
| ربط المهمة والتصدير عند توفر دليل قائم مخوّل | job عائلته operational_report أو operational_position، owner/actor المالك الأصلي، status ready، `_id=projection_key(spec)`، G يطابق المالي، source tuple مطابق R/status/source started_at/as_of، ووقت بدء job مطابق وقت capture. لا تخلط source.started_at مع job.started_at. |
| charge export عند توفر دليل قائم مخوّل | manifest charge يطابق owner + source tuple + G + job_id + producer SHA/RG. المالية نفسها current على G/basis. الصفوف المختارة تتحقق من hash والهوية/رقم الطلب/version الحالية ومن المصدر مجددًا. نقص صفحة أو قيد دفع/شحن يبقى unknown؛ لا يدل اكتمال manifest على اكتمال تكاليف كل طلب. |
| المخزون | I صالح، release مطابق، `observation_complete` و`within_observation_age_limit` وفق الحالة. سجل العمر/التحذيرات/unknown counts. هذا snapshot فيزيائي مستقل، `source_current` و`financial_revision` لا يثبتان من I. |

**حد الرصد:** balances لا يعرض job_id أو charge generation. مرجع تقرير الواجهة يساعد المطابقة ولا يثبت وحده نجاح charge publication. إذا لم تتوفر قراءة metadata أصلية مخوّلة، اكتب `exact_job_charge_binding=unconfirmed`؛ لا تنشئ عميل DB أو endpoint أو توسع projection/الهوية لإكمال الورقة.

المسار الأصلي يُنهي commit مهمة العرض ready أولًا، ثم يحاول التصدير المالي، وبعد نتيجة `updated` فقط يحاول charge export؛ كلاهما مشتق اختياري وقد يفشل دون إسقاط التقرير الجاهز. لذلك نجاح شاشة الملخص لا يكفي لإثبات G أو charges. هذه الحدود في [publish sequence](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/demand_read_jobs.py#L221) و[المطابقة](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_order_charge_export.py#L298) و[إخراج metadata](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_finance_read_model.py#L516).

## 4. الفرق بين MCP والواجهة عند cache غير جاهزة

`mezan_finance_balances` يستعمل `read_ready` وقراءات find_one فقط؛ لا build/enqueue/renew. تكراره ليس طلب تجهيز. أما GET الواجهة الأصلي فقد يقبل demand مشتقًا ويعيد202/preparing ويوقظ queue القراءة المخصصة؛ ليس probe محايدًا. لا يُستخدم قبل بوابة القبول المخوّل، ولا يُستبدل به POST refresh أو sync أو force queue.

إذا لم توجد لقطة: سجّل الحالة والخطأ والـretry metadata، ثم انتظر العامل الأصلي المهيأ أو الطلب الطبيعي من صفحة المالك بعد البوابة. في A46 توجد صيانة تلقائية للملخص الأصلي بهوية خدمة معاد تحققها ودون طلب MCP؛ لا تفعّلها هذه الورقة. TTL التقرير300 ثانية، ومدة demand30؛ ليست وعدًا بزمن اكتمال. سمّ G0 أول عينة رُصدت فعلًا وG1 العينة اللاحقة؛ لا تسترجع جلسة ماضية. قد يكون بقاء G نفسه داخل TTL صحيحًا. بعد انتهاء TTL تُعاد قراءة الصفحة بالطريقة العادية وتُقارن العلامات المتاحة؛ لا يُفترض G جديد لمجرد مرور الوقت، ولا يُنتقى رقم مراجعة تاريخي للحصول عليه.

عند 409 تغيير مراجعة أو جيل، ابدأ من manifest/status الجديد واربط الصفحات به فقط. `finance_mcp_snapshot_not_current` أو `finance_mcp_inventory_snapshot_not_ready` حالة عدم توفر، لا صفر. احفظ أخطاء403/429/503 وأسباب السعة/المهلة كما هي دون تجاوز guards أو زيادة الحدود. لا تعدّ صفحات جزئية تصديرًا كاملًا: اتبع next_offset، أو next_cursor الموقّع مع نفس section وR ودون offset إن عرضه المصدر؛ total قد يبقى مجهولًا حتى النهاية.

راجع [MCP read_ready](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_finance_read_model.py#L425) و[GET الطبيعي](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_workspace_demand_routes.py#L111) و[TTL](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_workspace_read_builders.py#L245).

## 5. المنتجات التسعة والتكلفة والمخزون

القائمة المعتمدة: `AMS10998`, `AMS13367`, `AMS13324`, `AMS11911`, `AMS11509`, `AMS13326`, `AMS13368`, **`AMS10011`**, **`"201"`**. البديل AMS10011 يحل محل AMS13354؛ لا يُختبر القديم كشرط عاشر.

لكل SKU سجل النتيجة الفعلية من product profitability وinventory availability، وحدود الصفحة والفترة، وهوية product/variant المثبتة، مكونات التكلفة المعروفة، completeness والفجوات، والكمية الفيزيائية/reserved/held/available أو null مع سببها. لا تقبل aggregate المنتج أو مخزون خيار آخر بدل الخيار المطلوب. هوية الخيار يجب أن تكون فريدة وتطابق owner/product/SKU؛ عدم وجود دليل stock للخيار المثبت يعطي مجهولًا، وليس توزيعًا من مخزون عام أو صفرًا مفترضًا.

لـAMS10011 توجد **مراجع هوية تاريخية فقط**: product1526914315، فضي1667313558، ذهبي1028542103. أعد التحقق من الكتالوج المحفوظ قبل استعمالها كمرشحات؛ لا تُعد أسعارها/كمياتها القديمة توقعات حية. ثم قارن الخيارين كلًا على حدة عند وجود دليل. مرجع القائمة: [السجل التاريخي](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/docs/operations/AMASI-AI-MANAGEMENT-20261226/LIVE-READ-ACCEPTANCE.json#L1).

لإثبات تكلفة تاريخية، اختر رقم طلب محفوظ أصليًا من الواجهة، واقرأ `mezan_order_profitability`. قارن المكونات ذات النطاق نفسه ببطاقة **المحاسبة والربحية** في `/orders-v2/<orderNumber>`، التي تطلب GET `/api/orders-v2/<orderNumber>/profitability` عند ظهورها؛ زر **تحديث التكاليف** يعيد GET نفسه، ولا يجيز تسوية أو كتابة. قارن طلبًا بخيار، وباقة إن وجدت، وحالة return/COD إن وجدت في السجل؛ عدم وجود مثال محفوظ ليس ترخيصًا لإنشائه.

**الأساس المالي:** بطاقة الواجهة تعلن هامشًا تقديريًا من قيمة الطلب **شامل الضريبة** قبل الرواتب/الإيجارات/المصروفات العامة. أدوات القرار قد تعرض هامش الطلب الأصلي **بعد فصل sales VAT الصريحة** وبنطاق قبل مصروفات مباشرة/مشتركة غير موزعة. لا تشترط مساواة الهامشين قبل محاذاة VAT والتكاليف ونطاق الإعلان. لا تُستبدل رسوم تاريخية معتمدة بأسعار عمولة اليوم، ولا تصبح رسوم Salla=0 أو VAT مفقودة برهان صفر. قيد دفع statement جزئي/محفظة ناقصة لا يثبت رسوم طلب كامل؛ shipping يحتاج الهوية/delivery/obligation ونطاقه الأصلي. المصدر: [البطاقة](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/frontend/src/components/orders/OrderProfitabilityCard.jsx#L34) و[نطاق الهامش](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/mezan_mcp/ads_decision_profit.py#L5).

واجهة المخزون الأصلية `/inventory-v2?tab=stock` أو التقارير تعرض الدليل الفيزيائي؛ لا تعتمد كمية Salla أو unlimited أو تكلفة opening تشغيلية بوصفها valuation مالية مؤكدة. تحفظ null/holds/failure كما هي.

## 6. مطابقة الأرصدة والحدود النهائية

`build_snapshot_from_report` يسقط parties وknown_summaries من التقرير الأصلي المكتمل، ولا يعيد تصنيفها. raw `summaries.receivable` في MCP يجمع outstanding_receivable ومنها رصيد الإعلانات المقدم. شاشة المركز المالي تعرض **الحقوق المسجلة لنا** باستبعاد هذا الرصيد من قسم الديون وتعرض **الرصيد الإعلاني المقدم** منفصلًا. لا تضفه ثانية إلى raw receivable، ولا تُعلن اختلاف مجموعين عطلًا قبل محاذاة العملة والمراجعة/cutoff وknown scope والـparty breakdown. المصدر: [الإسقاط](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_finance_read_model.py#L103)، [التجميع الأصلي](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_balance_service.py#L1371)، [عرض الديون والمقدم](https://github.com/AMASI-SA/AMASI-SA/blob/46f94cef0a1730ac61417a4048691903a2a37e36/backend/operational_financial_position_core.py#L945).

النجاح يسجل طبقات منفصلة: (أ) نشر مطابق، (ب) أدوات متاحة/JSON سليم/قراءات مربوطة بالمراجعة، (ج) native producer/G متوافقان، (د) job/charge binding مثبت أو غير مؤكد، (هـ) حالة دليل تكلفة ومخزون كل SKU. لا يرقّي subtotal أو هامش ضيق إلى `net_profit_sar` أو CPA مؤكدة أو أهلية توسع. `financial_coverage_complete=false` في العقد الحالي، وbusiness net/forecast/capacity قد تبقى null؛ هذه نتيجة صادقة لا تُبدل إلى صفر لإغلاق القبول. مراقب15000 ريال تشخيص لا ضمان hardcap، ولا إذن لإنشاء/تعديل حملات أو تشغيل فريق أو خدمة مدفوعة.

املأ `ACCEPTANCE-RECORD-TEMPLATE.json` لاحقًا بنسخة دليل جديدة خارج المصدر، دون الكتابة فوق هذه الورقة المجمدة. احتفظ بالمراجعات والأجيال والهوية والصفحات والأخطاء ونطاقات المبالغ؛ لا تحفظ بيانات العملاء أو secrets أو مراجع قيود داخلية في التقرير العام. هذه المهمة لم تُجرِ قراءة إنتاجية أو تنشئ عميلًا أو تطلق أي تقرير/مزامنة.
