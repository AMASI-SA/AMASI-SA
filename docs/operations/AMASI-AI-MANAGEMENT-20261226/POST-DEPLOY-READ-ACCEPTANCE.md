# خريطة قبول القراءة المالية بعد نشر مصرح — A3

المصدر المجمد: `19a4dbc21b48df3121d5941cf47aa3e0382065d0`، الشجرة `b72ceec1241982b37a00a344c74e5942ef61bc10`. هذا تقرير من المصدر فقط؛ لم تُقرأ قيم البيئة أو أسرار، ولم يُنفذ HTTP أو MCP أو queue أو تعديل مصدر. لا يثبت إعداد الإنتاج أو نجاح نشر.

## 1. شروط الأدوات الثماني

الأسماء: `mezan_product_profitability`، `mezan_order_profitability`، `mezan_business_profitability`، `mezan_campaign_profitability`، `mezan_inventory_availability`، `mezan_ads_budget_monitor`، `mezan_ads_decision_dashboard`، `mezan_ai_executive_dashboard`.

- إظهارها: `MEZAN_MCP_FINANCE_READ_ENABLED=true`؛ جميعها تحتاج OAuth scope الأساسي `MEZAN_MCP_REQUIRED_SCOPE` (افتراضيًا `mezan:read`) و`mezan:finance:read`. لا تتطلب scope كتابة أو تشغيل الفريق. قراءة مصروفات الإعلانات المحفوظة تقبل scope المالية نفسه، ولا تفرض scopes المزودين الإضافية.
- نجاح قراءة المخزون التفصيلية يحتاج أيضًا `MEZAN_MCP_INVENTORY_READ_ENABLED=true` وملاحظة مخزون أصلية صالحة ومستقلة. ظهور الوصف وحده لا يثبت ذلك؛ dashboards تصرح بالفجوة عند عدم توافره.
- `MEZAN_FINANCE_READ_MODEL_ENABLED=true` مطلوب للناشر المالي الأصلي والتقاط صادرات التقرير/رسوم الطلب التلقائية؛ ليس شرط إظهار الأسماء الثمانية.
- `MEZAN_MCP_FINANCE_OWNER_BINDING` JSON بأسماء حقول **دقيقة فقط**: `schema_version, issuer, subject, tenant_id, actor_id, enabled`. الإصدار integer 1، enabled=true، actor_id=tenant_id، ومطابقة issuer/subject/tenant للمصدر المهيأ وOAuth principal. الحد 4096 حرفًا، والهويات 1..512. يجب أن يبقى المستخدم الحقيقي owner ونشطًا وغير محذوف/معطل. سجل `mezan_mcp_actor_bindings_v1` اختياري؛ إن وجد يجب أن يطابق الهويات وأن يكون enabled وfinance_read_enabled=true، وإلا يرفض.
- إعداد OAuth من المصدر: `MEZAN_MCP_OAUTH_ISSUER` مطلوب؛ `MEZAN_MCP_OAUTH_AUDIENCE` أو resource URL؛ `MEZAN_MCP_OAUTH_JWKS_URL` أو issuer + `/.well-known/jwks.json`؛ `MEZAN_MCP_TENANT_CLAIM` افتراضي `mezan_tenant_id`؛ `MEZAN_MCP_RESOURCE_URL` الافتراضي public base + `/api/ai/mcp`. URLs عامة HTTPS بلا credentials/query/fragment؛ issuer مطابق حرفيًا. التوكن RS256/ES256 مع exp/iat/sub وtenant claim وصلاحياته. ليس browser JWT.
- يستدعي كل طلب مالي تحقق owner/release؛ الهوية الداخلية تحتاج verified_identity_available وcritical_file_hashes_match وfrontend_build_verified وهوية source/release صحيحة. لا يغني ذلك عن verify الإنتاج الرسمي.

المراجع: `backend/mezan_mcp/ads_decision_read.py:16,23,76,143`؛ `finance_read.py:105,261,301`؛ `security.py:31,271,360`؛ `inventory_read.py:46`؛ `ads_decision_marketing.py:101`؛ `operational_finance_read_model.py:34`.

## 2. ترتيب قبول قصير بعد النشر فقط

1. لا فتح workspace ولا تجهيز job حتى يرى المالك Deployment Succeeded أحدث، وينجح الأمر الرسمي أدناه بثلاثة فحوصه الداخلية على الهوية المصرح بها. هذا شرط سابق لأي إجراء ذي حالة؛ لم ينفذ هنا.

```bash
python scripts/production_release_guard.py verify --url https://mezansalla.com
```

2. فحص الكتالوج عبر `tools/list` (الأمر لا ينفذ أداة مالية):

```bash
python scripts/verify_amasi_ai_mcp.py https://mezansalla.com/api/ai/mcp --finance
```

3. فحص قراءة محدودة، بعد تجهيز OAuth bearer المصرح به خارج المحادثة في `MEZAN_MCP_BEARER_TOKEN`؛ لا يمرر التوكن في سطر الأوامر:

```bash
python scripts/verify_amasi_ai_mcp.py https://mezansalla.com/api/ai/mcp --finance --check-data --sku <AUTHORIZED-KNOWN-SKU> --from-date YYYY-MM-DD --to-date YYYY-MM-DD
```

يُستبدل SKU والأيام فقط بقيم مصرح بها. يتحقق الأمر من الأوصاف الثمانية/scopes/effects، ثم يقرأ budget monitor، ومع SKU يقرأ product profitability بحد 1. لا ينفذ جميع الأدوات الثماني ولا يثبت الدقة المالية؛ القيمة `financial_accuracy_verified` تبقى false في المصدر. لا حاجة لإضافة خيارات الفريق/الكتابة/السلطة/المزودين. verifier يثبت scopes الافتراضية حرفيًا؛ إن تغير الأساسي عن `mezan:read` فإن هذا العقد المحدد يرفض، فلا يُتجاوز لتجميل النتيجة.

4. بعد نجاح endpoint `tools/list` والقراءات، يُفحص **inventory الأدوات في اتصال ChatGPT نفسه** بحثًا عن الأسماء الثمانية؛ نجاح endpoint لا يثبت أن اتصال ChatGPT جُدّد أو عرضها. هذه خطوة لاحقة، لا استدعاء حي ضمن هذا التقرير.

5. عند الحاجة، تُقرأ حالة `mezan_finance_balances` بقسم `status` وطلب أصلي واحد بـ`mezan_order_profitability` من هوية المالك نفسها. هذه قراءات محفوظة ولا تنشئ jobs. تبقى فجوات المصاريف/الضريبة/المرتجعات صريحة؛ هامش الطلب الأصلي ليس صافي ربح/CPA أو إذن توسع. لا توقع رقميًا مفروضًا على بيانات الإنتاج.

المراجع: `scripts/verify_amasi_ai_mcp.py:43,73,78,112`؛ `scripts/verify_mezan_mcp_gateway.py:41`؛ `backend/operational_finance_read_model.py:328`؛ `backend/mezan_mcp/ads_decision_read.py:143`.

## 3. إجراء إنشاء أول تصدير أصلي — ذو حالة

بعد التحقق الرسمي **وبإذن إجراء التجهيز**، المسار الأصلي هو `GET /api/operational-balances/workspace/report` (`operational_report`) أو `GET /api/operational-balances/workspace/position` (`operational_position`) بصفة المالك نفسه. عند غياب النتيجة الجاهزة يستدعي `demand(...)` ثم `wake_read_projections()` ويعيد 202. قد ينشئ/يجدد طلبًا دائمًا ويكتب حالة/صفحات مشتقة؛ GET هنا ليس probe محايدًا. وحتى مسار ready قد يسجل delivery diagnostics.

يُنفذ builder الأصلي داخل capture_scope، ويعاد استعمال الحالة/التقرير المحسوبين دون قراءة جديدة للجذر. بعد التزام ready الأصلي، يحاول `publish_capture` المالي؛ فقط إذا أعاد `updated` يحاول ناشر order charges. كلاهما ضمن `min(8s, بقية عمر الطفل الأصلي)`، وعمر job الأصلي 180s دون تمديد. الكتابة مقتصرة على `operational_finance_read_models_v1` و`operational_order_charge_models_v1` و`operational_order_charge_pages_v1` المشتقة؛ لا مصدر مالي أو مزود أو enqueue إضافي من هذين الناشرين.

الشروط: علما finance_read وfinance_read_model مفعلان، family أصلية من المذكورتين، actor=owner، owner binding صالح حيًا، مصدر active/revision/started_at/as_of متطابق، وهوية الإصدار الموثقة. الناشر الاختياري قد يفشل دون إفشال ready؛ لذلك ready وحده لا يثبت وجود التصدير. وإذا أعاد GET ready محفوظًا أصلًا، فلا يمر builder/capture من جديد. لا يُقترح مسح cache أو فرض job أو رفع حدود. مسار legacy `GET /api/operational-balances/reports` يحسب مباشرةً وليس مسار التقاط demand-job الموصوف.

الإثبات اللاحق يكون بالقراءة: نموذج مالي current_for_revision/ready مع release الحالي، ثم مصدر رسوم الطلب المؤهل والجيل الحالي ضمن order read. مصدر MCP يمرر `release=db.release` وميزانية مشتركة للقارئ المختار؛ يحافظ على owner/current-order/source/generation/release وفحوص خارج snapshot. لا يحول فقدان/قدم/غموض الدليل إلى صفر أو شهادة كاملة. ولا يثبت قراءة صفحة واحدة كل مخزن المالك.

المراجع: `backend/operational_workspace_demand_routes.py:37,111,177,182`؛ `backend/demand_read_jobs.py:31,202,220,234`؛ `backend/operational_finance_native_export.py:37,82,120`؛ `backend/mezan_mcp/ads_decision_sources.py:280`؛ `backend/mezan_mcp/ads_order_cost_evidence.py:579,597,639`؛ `backend/operational_balance_routes.py:1301`.

## 4. استقلال الفريق وحدّ مفتاح cursor

قراءة الأدوات المالية الثماني لا تتطلب `MEZAN_AI_TEAM_WORKER_ENABLED=true`. يمكن إبقاء AI team worker معطلًا؛ executive dashboard يقرأ حالة الفريق المحفوظة ولا يشغّل نماذج أو مهام. عامل demand الأصلي ومسار read-model مشتقان مستقلان عن فريق AI.

في A3، `finance_stream.cursor_key()` يقرأ **`JWT_SECRET` فقط** ويشترط `len(secret)>=32`، وإلا `record_cursor_key_unavailable` 503. لا خيار سر cursor مخصص موجود في هذا المصدر، ولا يصلح OAuth/JWKS بديلًا له. هذا المؤشر يخص قراءة سجلات المالية native paginated؛ لا تستدعيه الأدوات الثماني أو verifier المالي. لذلك قبولها لا يتطلب تدوير JWT أو استخدام records cursor. لا نعرف طول أو تهيئة مفتاح الإنتاج؛ إذا احتاجت records وكان المفتاح الحالي قصيرًا فلا إعداد مخصص مدعوم في A3 يحقق ذلك دون تغيير آخر.

المراجع: `backend/mezan_ai_team_runtime.py:50,513`؛ `backend/background_worker_runner.py:79`؛ `backend/mezan_mcp/ai_executive.py:1`؛ `backend/mezan_mcp/finance_stream.py:27`.
