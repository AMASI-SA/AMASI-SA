# A4 — خطة قبول بعد النشر، قراءة من المصدر فقط

المصدر **`9feab1e9f053b0c03422b56beba5b3fede7adcf1`**، base **`14ff3e48641983090b51736b68c5cfc74ced8454`**، candidate SHA256 **`28a9ad2b48e05c99f752ffe94b140eabc2b1f63972594055c3f99312ca1b0682`**، والهدف **`rg5-dbcc5c2a3a34966c9eb5f33c4b2836e5b688acb6cf89d746b8b6a1497957f332`**. ملف B/هوية deployment النهائية لم تُنشأ بهذه الخطة؛ تؤخذ لاحقًا من التحضير الرسمي. لا calls حية أو تغيير مصدر/Git/app/lease أو تشغيل worker/ads/paid service هنا.

## 1. إثبات نقل الخريطة وحدوده

قارنت ملفات mapA3 الـ22 من Git19a4 وGit9feab1: **22/22 تطابق المحتوى وblob OID وmode وSHA256**، مع مطابقة بصماتها المسجلة سابقًا. التفاصيل في `POST-DEPLOY-A4-SOURCE-EQUIVALENCE.json`. إذن لا delta في flags/scopes/owner binding/native export/الأدوات الثماني/cursor داخل تلك الملفات. هذا **تكافؤ مصدر لا runtime proof**؛ A4 يحتوي تحديث projection/display/اختباره من14ff خارجها، ومقارنته الحية ما زالت لازمة. native candidate review الخاص بـroot محفوظ ببصمة `e8c8fb2ba8d14a0371c2743b1d5eaaa04bf569dd54b69fd6c6675b12b730a4a2`، وهو إثبات artifact فقط.

الـflags المطلوبة كما فيA4: `MEZAN_MCP_FINANCE_READ_ENABLED=true` لإظهار الثماني، ومعه `MEZAN_FINANCE_READ_MODEL_ENABLED=true` للتصدير المالي الأصلي؛ المخزون يحتاج أيضًا `MEZAN_MCP_INVENTORY_READ_ENABLED=true` وملاحظة أصلية صالحة. OAuth يحتاج scope الأساسي (افتراضي `mezan:read`) و`mezan:finance:read` وربط `MEZAN_MCP_FINANCE_OWNER_BINDING` الدقيق: schema_version1/enabled true، issuer/subject/tenant مطابقون للـprincipal، actor_id=tenant_id، ومستخدم owner حي. سجل DB binding اختياري؛ إن وجد يجب أن يبقى enabled/finance_read_enabled ومطابقًا. لا تكفي جلسة browser JWT أو صلاحيات موظف. إعداد issuer/JWKS/audience/tenant claim والتفاصيل الكاملة فيJSON؛ لم أفحص قيم الإنتاج.

يمكن بقاء `MEZAN_AI_TEAM_WORKER_ENABLED` معطلًا؛ مسار demand/report والـread-model مستقل عن فريق AI. `finance_stream` ما زال يستخدم JWT_SECRET وحده بطول≥32 للسجلات paginated، ولا خيار cursor-secret مخصص فيA4. الأدوات الثماني وverifier المالي لا يستخدمان هذا المؤشر؛ لا تدوير JWT ضمن قبولها.

## 2. gate إلزامي قبل أي تقرير ذي حالة

بعد نشر مصرح بهوية B المراجعة، يلزم Deployment Succeeded أحدث ونجاح الأمر الرسمي بفحوصه الثلاثة الداخلية على source9feab1/targetrg5-dbcc/هوية التحضير والـhashes الصحيحة، وJSON build-meta/MIME، وإغلاق lease كما يحدد البروتوكول:

```bash
python scripts/production_release_guard.py verify --url https://mezansalla.com
```

قبل ذلك لا يُفتح workspace/report/position ولا تُنشأ jobs. **GET** `/api/operational-balances/workspace/report` و`/workspace/position` قد ينشئان/يجددان demand دائمًا ويوقظان عامل القراءة ويحفظان صفحات مشتقة؛ polling GET ليس probe محايدًا. بعد verify3 الإجراء الأصلي للمالك مصرح لتجهيز القراءة، مع بقاء source المالية بلا كتابة. لا تضغط refreshBalances الذي يستدعي POST `/operational-balances/refresh` ولا sync/import/backfill/reprice/save.

## 3. أول native finance/order-charge export

ابدأ بـ`mezan_finance_balances` قسمstatus، فيقرأ الحالة دون تجهيز. يفتح المالك بعدها التقرير الأصلي من workspace بصلاحياته الأصلية؛ إن لم توجد ready محفوظة تشغّل المهمة الأصلية report/position. capture يعيد استخدام الحالة والتقرير المحسوبين، وبعد نشر ready يحاول finance export ثم order-charge export، بحد مشترك min(8s،بقية180s الأصلية). الكتابة في read models/pages المشتقة فقط.

**ready وحده لا يثبت export**؛ الناشر اختياري، وفشله لا يلغي التقرير. وGET قد يرجع ready قديمة دون builder/capture جديد. افحص current_for_revision/release الحالي ثم مصدر رسوم طلب واحد مؤهل وجيله؛ عند الحاجة انتظر انتهاء cache الأصلي وأعد فتح التقرير الطبيعي، دون مسح/force أو كتابة مالية. قارن `source_revision/as_of` الفعليين بعد النشر؛ لا تثبّت revision18780 التاريخي أو حد858MB بوصفه وضعًا حيًا. عند أي capacity/stale/generation/charge gap سجله صراحة ولا ترفع الحدود أو تصنع شهادة.

## 4. اكتشاف الأدوات ثم قبول الثماني فعلًا

بعد gate فقط:

```bash
python scripts/verify_amasi_ai_mcp.py https://mezansalla.com/api/ai/mcp --finance
python scripts/verify_amasi_ai_mcp.py https://mezansalla.com/api/ai/mcp --finance --check-data --sku AMS10998 --from-date "YYYY-MM-DD" --to-date "YYYY-MM-DD"
```

تُستبدل YYYY-MM-DD في الموضعين باليوم الأصلي المختار نفسه. Bearer من `MEZAN_MCP_BEARER_TOKEN` فقط، دون طباعته أو CLI token. الاستدعاء الأول tools/list؛ والثاني budget monitor وproduct واحد فقط. **لا يختبر جميع بيانات الثماني ولا يثبت الدقة المالية**؛ لذلك يلزم الاستدعاءات الثمانية التالية، كما تحفظJSON arguments/شروط كل واحد. اختر يومًا تاريخيًا واحدًا مناسبًا بالتوقيتRiyadh، `compare_previous=false` وlimit1 حيث يدعمه schema؛ order يأخذ order_number قائمًا فقط، وbudget يأخذ{}. نافذة executive الداخلية الأوسع تصرح بها، وقد تفشل بحد سعة؛ ذلك blocker لا قبول مكتمل.

| الأداة | أساس المقارنة الأصلية |
|---|---|
| `mezan_ads_budget_monitor` | Saved account-hour spend for current Riyadh day, explicit Mezan FX and connected account set |
| `mezan_order_profitability` | Owner order detail OrderProfitabilityCard and frozen actual order cost/charge evidence |
| `mezan_product_profitability` | Same selected purchased lines/variants and historical cost authority; repeat for all nine SKUs |
| `mezan_inventory_availability` | Original operational physical availability view for the same product/variant/location and observation |
| `mezan_business_profitability` | Native same-period order cohort, payroll/recurring accrual components and period account-hour advertising totals |
| `mezan_campaign_profitability` | Original campaign view with the exact account/campaign/dates and separated platform versus Salla attribution |
| `mezan_ads_decision_dashboard` | Details already accepted above, identical chosen period/cohort |
| `mezan_ai_executive_dashboard` | Saved financial/ads/inventory/team status; its extra built-in period windows are separately disclosed |

كل نتيجة ناجحة يجب أن تبقى read_only وrelease9feab1/rg5-dbcc. في budget يجب أن يبقى `automatic_spend_enforcement=false`، وفي business `net_profit_sar=null` وفق العقد الحالي؛ لا تُفعّل سلطة أو worker لتحويلهما إلى قيم. source gaps/null نتائج آمنة، لكنها لا تعني تحقق رقم مالي مفقود. تنفذ الخطوات لاحقًا، لا في هذه الخطة.

بعد tools/list والاستدعاءات، افحص **inventory اتصال ChatGPT نفسه** للأسماء الثمانية canonical مع مراعاة prefix الاتصال، واستدعاء قراءة صغير من الاتصال؛ catalogueHTTP وحده لا يثبت الاكتشاف في ChatGPT. إن لزم يستعمل المالك refresh الاتصال المعتاد فقط، دون توسيع scopes أو تشغيل worker/ads.

## 5. المنتجات التسعة والبديل المعتمد

| # | SKU | product ID محفوظ سابقًا، يعاد ربطه | حالة الهوية السابقة |
|---:|---|---|---|
| 1 | `AMS10998` | 458846001 | هوية كتالوج سابقة فقط |
| 2 | `AMS13367` | 2111081193 | هوية كتالوج سابقة فقط |
| 3 | `AMS13324` | 700752548 | هوية كتالوج سابقة فقط |
| 4 | `AMS11911` | 857133413 | هوية كتالوج سابقة فقط |
| 5 | `AMS11509` | 669955132 | هوية كتالوج سابقة فقط |
| 6 | `AMS13326` | 610263299 | هوية كتالوج سابقة فقط |
| 7 | `AMS13368` | 1123310801 | هوية كتالوج سابقة فقط |
| 8 | `201` | 1824209322 | هوية كتالوج سابقة فقط |
| 9 | `AMS10011` | 1526914315 | بديل AMS13354؛ الذهب/الفضة يعاد ربطهما |

الذهبيAMS10011 variant `1028542103`/option_value `2118146179`، والفضي variant `1667313558`/option_value `746273154`. هذه هويات قراءة قديمة لإعادة التحقق، وليست قبول مخزون/تكلفة حاليًا؛ لا تستعمل41/44 منسلة كقيم قبول للمخزون المادي، ولا صفر تكلفة سلة. AMS13354 مستبدل بتفويض المالك، ولا يُختلق له منتج أو طلب.

لكلSKU: أعد مطابقة الكتالوج، ثم product profitability وinventory بالمرشح نفسه واليوم نفسه، وحدد طلبًا تاريخيًا موجودًا مؤهلًا بخياره/كمّيته/حروفه/موارده أوبكجه الفعلي كما حفظه النظام. كرر AMS10011 للونين عندما تتوافر طلبات حقيقية. إن لم يوجد طلب مؤهل تسجل **catalogue_only_no_eligible_historical_order**: يمكن إثبات عمل القراءة لكن القبول المالي لذلك المنتج يبقى pending. لا تنشئ طلبًا تجريبيًا أو تغيّر التكلفة لتكمل الخانة.

## 6. مقارنة شاشات المالية دون formula fork

المقارن الأصلي للطلب هو `frontend/src/components/orders/OrderProfitabilityCard.jsx` → GET `/orders-v2/{order_number}/profitability`، القارئ المحدود `backend/order_profitability_summary.py`، ومصدر line cost هو `order_cost_authority`. قارن المكونات ذات الأساس نفسه فقط، لا الرقم النهائي بالاسم:

- `revenue_sar` إجمالي الطلب الأصلي بعد الخصم، ثم sales VAT وexVAT منفصلان. الـUI قد يعرض الإجمالي شامل الضريبة وتقدير current catalog/settings؛ MCP يشترط التاريخي الفعلي. لا يرقّى تقدير UI إلى proof.
- الهامش المسمى فيMCP يعيد استخدام reducer الأصلي `summarize_order_profitability` ويطرح VAT الصريح. المقارنة بهامشUI ممكنة فقط عند تطابق المدخلات التاريخية والرسوم والشحن. تكلفة/ضريبة مفقودة تبقىnull؛ explicit VAT0 مختلف عن الغياب. قارن fee net+VAT مرة واحدة، وshipping expense دون إعادة إضافة VAT المسترد.
- تكاليف المورد والموارد/التخصيص/التغليف والبكجات والخيارات من نفس frozen actual/approved correction؛ لا current repricing ولا جمع المكون مرتين. وثق اختلاف scope/history بدل تغيير المعادلة لتطابق شاشة.
- business يقارن نفس cohort/الأيام، payroll والالتزامات الدورية الأصلية وperiod ads مرة واحدة؛ لا تُطرح allocations الطلبات مرة ثانية أو توزعshared expenses افتراضًا. صافي الربح/CPA/forecast/experiment budget المجهولة لا تصبح مكتملة من contribution margin معروف.
- campaign يقارن account/campaign/period نفسها، مع platform vsSalla منفصلين وowner واحد للإسناد/طلب؛ ambiguous/unattributed/gross-vs-exVAT/FX أوrefund لا تُطمس.
- inventory يقارن native physical/reserved/held/available ضمن المنتج/الخيار/الموقع والملاحظة نفسها؛ financial revision مختلفة عنinventory generation. labels أوSalla quantity/unlimited ليست stock proof.

سجّل مقارنة في أصغر وحدة مالية عندما تتساوى scopes، مع timestamp/revision/release وproof/gaps. عند تغير revision/as_of أعد القراءة المعنية فقط؛ لا تثبّت source أو تُعد تسعير التاريخ. طلب ملغي/مرتجع يُراجع بمستنداته الأصلية الموجودة؛ إن تعذر الربط يبقى reconciliation gap. تحفظ الأدلة بلا عميل/هاتف/إيميل أوraw provider/files/journal refs.

## حدود الإثبات والحفظ

هذه خطة من المصدر، **0 calls حية/0 runtime financial acceptance**. لم تتغير الأدلة السابقة: تحققنا من41ملفًا في manifest القديم وبصمته `af317ab577857cbb9bb4365a874b646e9ad9da278a8267eac192c537ae8967e2`، بما فيهاcandidate/summary؛ لم يُعدّل ذلكmanifest. ملفاتالخطة الجديدة لها manifest مستقل. أي gap فيVAT/refund/expenses/attribution/inventory/FX/capacity يبقى gap؛ لا source write أوcost-formula fork أوworker/ads/paid activation لتمرير القبول.
