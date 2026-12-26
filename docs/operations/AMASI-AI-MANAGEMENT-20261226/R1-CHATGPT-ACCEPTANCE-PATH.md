# مسار قبول أدوات Mezan الثماني في ChatGPT بعد نشر R1

النتيجة الحالية من **metadata والمصدر فقط**: اتصال Mezan يعرض55 أداة، ولا واحدة من الثماني الجديدة ضمن inventory الحالي. لا توجد أداة متاحة لتحديث catalogue اتصال Mezan أو لتمرير JSON-RPC عام عبر OAuth هذا الاتصال. المسار الممكن بعد النشر وverify3 هو فحص catalogue العام، ثم إعادة اكتشاف أدوات الاتصال القائم من واجهته العادية إن بقي inventory قديمًا، ثم استدعاء الثماني عبر اتصال Mezan نفسه. لم يحدث refresh أو استدعاء مالي أو HTTP أو تغيير اتصال/إذن في هذه المراجعة.

## حسم HTTP وOAuth

**`POST tools/list` عام بلا bearer في مصدر A4/B4.** يعيده gateway.py:357–358 قبل قراءة Authorization عند362. `initialize` يعلن `tools.listChanged=false`؛ لا توجد من هذا العقد إشعارات تلقائية بتغير قائمة الأدوات. أمر القبول الموجود التالي يعمل catalogue-only حتى لو لم يوجد `MEZAN_MCP_BEARER_TOKEN`:

```text
python scripts/verify_amasi_ai_mcp.py https://mezansalla.com/api/ai/mcp --finance
```

الأمر يستخدم `_rpc(endpoint, "", 1, "tools/list")` صراحةً، ويتحقق من أسماء الثماني وعدم تكرارها وreadOnly/idempotent/scopes وadditionalProperties. هذه خطوة مستقبلية **بعد verify3**؛ لم أنفذ HTTP الآن، ولا أستنتج أن proxy/config الإنتاج تطابق المصدر بالفعل. المطلوب JSON-RPC POST، وليس GET للـendpoint.

أما `--check-data` فيحتاج bearer مستقلًا، ولا يقرأ token اتصال ChatGPT أو يستخرجه. لم أفترض وجود هذا المتغير ولم أفحص قيمته. وحتى بوجود token مصرح مستقلًا فإنه يختبر budget monitor ومنتجًا واحدًا فقط، وليس بيانات الثماني. لذلك المسار الأساسي للبيانات هو الأدوات native التي ستظهر في inventory اتصال Mezan بعد إعادة الاكتشاف؛ يتولى الاتصال OAuth دون token في CLI أو browser storage أو أدوات وسيطة.

## الأدوات المتاحة وما لا تثبته

- الظاهر ماليًا الآن: `mezan_finance_manifest` و`mezan_finance_balances` و`mezan_finance_records` و`mezan_inventory_snapshot`. لا واحدة من55 أداة تعرّض `tools/list` أو dispatcher عامًا لـ`tools/call`.
- `mezan_health` ينفذ `db.ping()` ويرجع فقط ok/service/environment/access/qoyod_network_access/server_time. لا يعيد catalogue أو flags أو release identity. `mezan_get_system_status` يعيد وصول DB وعدد الإخفاقات، وليس catalogue. لا يصلح health وحده لإثبات تفعيل الثماني.
- أدوات Plugin Management الست هي search/get permissions/get dependencies/suggest/update permissions/uninstall. لا تدعم refresh tools. أدوات الفحص لا تحدث inventory، وتغيير الإذن أو إزالة الإضافة ليس بديلًا لتحديث الاكتشاف. لم أستدعِ أيًا منها.
- `app_19f79322b810` يملك117 أداة باسم «ادارة اماسي»، ووصفه العام «تطبيق chatgpt»؛ محتواه إدارة متجر Salla (orders/products/inventory/dashboard وغيرها). ليس إدارة اتصالات ChatGPT ولا بديلاً لحساب Mezan المالي الأصلي. حفظت أسماءه وأمثلة قصيرة فقط، لا أوصافه الضخمة.

## شروط الاتصال القائم

الثماني تطلب نفس scope المالي القائم للأدوات الثلاث القديمة: الأساسي `MEZAN_MCP_REQUIRED_SCOPE` (افتراضيًا `mezan:read`) مع `mezan:finance:read`. لا يتطلب ظهور أسماء جديدة بحد ذاته OAuth scope جديدًا. يظل ذلك مشروطًا بأن الاتصال الحالي يملك هذين grant فعلًا وبنفس الربط الدقيق للمالك؛ visibility ليست إثبات grant. جميعها تستخدم `finance_read.authorize` نفسه. لا owner/tenant/principal من arguments، ولا استبدال لجلسة browser JWT، ولا توسيع scopes أو إنشاء binding جديد.

ظهورها على السيرفر يحتاج `MEZAN_MCP_FINANCE_READ_ENABLED=true` من التهيئة الأصلية؛ بيانات المخزون تحتاج flag/observation الخاصين بها والتصدير المالي الحالي يحتاج native read-model/export proof. اكتشاف الأدوات لا يشغّل AI worker أو ads أو paid services. لم أفحص قيم تهيئة الإنتاج أو grants.

## أقصر تسلسل قبول فعلي بعد verify3

1. يثبت root أولًا نجاح النشر المرئي وofficial verify3 للهوية المجهزة A4/9feab1 وRG5-dbcc؛ لا queue قبلها.
2. ينفذ فحص catalogue العام أعلاه بلا bearer. إن غابت الثماني هنا فالعائق server release/config؛ تحديث UI لن يخلق descriptor مفقودًا.
3. يفحص inventory اتصال ChatGPT نفسه. إن ظهر catalogue HTTP بالثماني وبقي inventory قديمًا، يستخدم واجهة إدارة **اتصال Mezan الموجود** لإعادة اكتشاف/تحديث الأدوات إن أتاحت ذلك، ثم يعيد فحص inventory. لم أشاهد اسم زر أو توفره في UI؛ إن لم يتوفر يبقى client-discovery blocker. لا حذف/إعادة تثبيت أو منح أذونات إضافية كحل بديل.
4. عندما تظهر الثماني، يطابق الأسماء canonical مع prefix الاتصال الفعلي ويستدعي كل أداة مرةً بقراءة صغيرة من **الاتصال نفسه** وبالـarguments التالية بعد استبدال placeholders بقيم أصلية متحقق منها. لا يتم إنشاء dispatcher أو استدعاء اسم غائب عن inventory.

| أداة native متوقعة بعد الاكتشاف | قالب arguments من خريطة A4 |
| --- | --- |
| `mezan_ads_budget_monitor` | `{}` |
| `mezan_order_profitability` | `{"order_number":"<EXISTING_CONFIRMED_NATIVE_ORDER>"}` |
| `mezan_product_profitability` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false,"sku":"AMS10998","limit":1}` |
| `mezan_inventory_availability` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false,"sku":"AMS10011","limit":1}` |
| `mezan_business_profitability` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false}` |
| `mezan_campaign_profitability` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false,"platform":"<CONNECTED_PLATFORM>","account_id":"<NATIVE_ACCOUNT>","campaign_id":"<NATIVE_CAMPAIGN>","level":"campaign","limit":1}` |
| `mezan_ads_decision_dashboard` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false,"limit":1}` |
| `mezan_ai_executive_dashboard` | `{"period":"custom","from_date":"<MATCHED_RIYADH_DAY>","to_date":"<SAME_DAY>","compare_previous":false,"limit":1}` |

5. يطابق المالك نتائج التفاصيل مع شاشات Mezan الأصلية على نفس الفترة/revision/basis، ثم الملخصات. يوم Riyadh واحد وlimit1 حيث يسمح schema؛ budget يومه الحالي وorder بطلب أصلي قائم. المخزون له generation مستقلة. executive له نوافذ داخلية إضافية موضحة وقد يصطدم بالسعة؛ هذا عائق وليس نجاحًا جزئيًا مكتملًا.

قد يتطلب أول export فتح المالك التقرير الأصلي workspace/report **بعد verify3**. هذا GET ذو حالة قد ينشئ/يتابع demand job ويكتب read-model/order-charge exports مشتقة بعد نجاح التقرير؛ ليس probe اكتشاف محايدًا. لم أفتحه ولا أقترح أي queue قبل التحقق. لا تعيد أدوات MCP بناء التقرير ولا تشغّل worker لتوفير قراءة المال.

## تفسير النتائج وحدود الدليل

- catalogue8/inventory0 = عائق اكتشاف عميل؛ catalogue0 = عائق مصدر/flags السيرفر؛ inventory8 مع401/403 = عائق grant/owner binding، دون تغييرهما أثناء القبول.
- pending/unknown/capacity في القراءة يبقى كذلك؛ لا رفع حدود ولا افتراض صفر. baseline الذي زوّد به root (18818 وصفوف/سعة ومصدر0d198/RG5-c839 السابق) ليس قراءة جديدة هنا ولا يثبت نشر R1.
- catalogue العام لا يثبت grants أو binding أو جاهزية native exports أو صحة الحسابات. قبول البيانات يستلزم الاستدعاءات native الثمانية والمقارنة الأصلية، وليس مجرد ظهور الأسماء.
- جميع HTTP/data/UI refresh/permission inspection الفعلية بقيت **غير منفذة** في هذه المهمة؛ لم يُطلب من المالك أي إجراء قبل النشر.

`OBSERVED-TOOL-METADATA.json` يحفظ inventory المقروء، و`SOURCE-EVIDENCE.json` يحفظ بصمات ومقاطع مصدر الستة (Git A4=B4)، و`FUTURE-8-TOOL-CASES.json` يحفظ القوالب. جميع73 بصمة في manifest تقرير B المجمد بقيت مطابقة. لم تُعدَّل أدلة B أو R2 أو أي source/Git/app/lease.
