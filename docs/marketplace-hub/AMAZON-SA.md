# Amazon.sa — سجل القدرات وعقد المحاكاة

مرجع المهمة: [#2677](https://github.com/AMASI-SA/AMASI-SA/issues/2677). تحقق وثائقي بتاريخ 30 ديسمبر 2026. هذا تسليم اصطناعي معزول؛ لم يُطلب تفويض حساب بائع، ولم تُرسل طلبات إلى SP-API أو Amazon Ads أو مستودع أو محاسبة. نجاح اختبارات المحول لا يثبت اتصالًا حيًا أو اكتمال الترخيص.

## السوق والترخيص

السعودية هي `A17E79C6D8DWNP` وفق [Store Identifiers](https://developer-docs.amazon/sp-api/docs/store-identifiers). وجهتها ضمن منطقة أوروبا هي `https://sellingpartnerapi-eu.amazon.com` وفق [SP-API Endpoints](https://developer-docs.amazon/sp-api/docs/sp-api-endpoints). لا تُستنتج صلاحيات الحساب من وجود السوق في قائمة الوثائق.

يتطلب الاتصال تسجيل تطبيق ثم تفويض البائع أو تفويض التطبيق الخاص ذاتيًا، مع تبادل LWA refresh token من الخادم للحصول على access token. تبقى بيانات اعتماد التطبيق والتوكنات في مخزن أسرار خادمي؛ لا تدخل إلى الواجهة أو Git أو السجلات. انظر [Connect to SP-API](https://developer-docs.amazon/sp-api/docs/connecting-to-the-selling-partner-api) و[التفويض الخاص](https://developer-docs.amazon/sp-api/docs/self-authorization). منذ أكتوبر 2023 لم تعد مفاتيح IAM أو توقيع SigV4 شرطًا لهذه الاتصالات؛ لا يُضاف إعداد قديم غير مطلوب. [إعلان Amazon](https://developer-docs.amazon/sp-api/changelog/sp-api-will-no-longer-require-aws-iam-or-aws-signature-version-4).

## مصفوفة القدرات

| المسار | الدليل والإصدار | متطلبات/حدود التأهيل | حالة هذا التسليم |
|---|---|---|---|
| قراءة الطلبات | [Orders API](https://developer-docs.amazon/sp-api/docs/orders-api)، الإصدار `2026-01-01`: `searchOrders` و`getOrder` | دور معتمد مثل Inventory and Order Tracking ضمن أدوار العملية، ثم تفويض البائع. حقول PII تحتاج أدوارها؛ لا نطلبها للمحاكاة | `getOrder` عبر ناقل وهمي من عينة منشورة منقّحة؛ عينة المصدر بريطانية وليست دليل اتصال سعودي. النقل الحي والمصادقة والصفحات غير مفعلة |
| المنتجات والأسعار والصور والوصف ورصيد البائع | [Listings Items](https://developer-docs.amazon/sp-api/docs/listings-items-api)، `2021-08-01` | Product Listing أو Inventory and Order Tracking حسب العملية؛ الأهلية ونوع المنتج ومتطلبات السوق تُؤكّد للحساب. قبول الإرسال لا يساوي نشرًا ناجحًا | لا كتابة؛ الربط المستقبلي يحتاج فحص نتائج المعالجة |
| متطلبات المنتجات والخيارات | [Product Type Definitions](https://developer-docs.amazon/sp-api/docs/product-type-definitions-api)، `2020-09-01` | مخططات تختلف حسب السوق ونوع المنتج والبائع؛ يجب جلب مخطط النوع قبل بناء عرض أو عائلة خيارات | لا استنتاج للخيار من اسم المنتج أو SKU |
| رصيد Amazon FBA | [FBA Inventory summaries](https://developer-docs.amazon/sp-api/docs/get-fba-inventory-summaries)، `v1` | Product Listing في تعليمات هذا الاستخدام. كميات شبكة Amazon مستقلة عن مستودع أماسي | `platform` منفصل عن `merchant`؛ لا حجز أو تعديل رصيد |
| العمولات والتسويات | [Finances](https://developer-docs.amazon/sp-api/docs/finances-api)، `2024-06-19`، ومنها `listTransactions` | Finance and Accounting. الربط مع التحويل البنكي والفواتير والضرائب يحتاج مطابقة فعلية وعقد الكاتب المحاسبي | لا تقرير مالي مزعوم، ولا قيد أو إرسال إلى قيود |
| تحديثات الطلب | [ORDER_CHANGE](https://developer-docs.amazon/sp-api/docs/tutorial-subscribe-to-order-change-notification)، و[مخطط الإشعار](https://developer-docs.amazon/sp-api/docs/notification-type-values)، `1.0` | مسار SQS رسمي مع إعداد الوجهة والاشتراك. ليس webhook HTTP عامًا مفترضًا | لا اشتراك؛ هذا المحول يقرأ snapshot ولا يحلّل الإشعار |
| الشحن والإلغاء | [Orders API](https://developer-docs.amazon/sp-api/docs/orders-api) | توثيق `cancelOrder` للبائع و`confirmShipment` لا يثبت أهلية برنامج الشحن أو طباعة البوليصة لحساب سعودي معيّن | الشحن الجزئي يُمثّل اصطناعيًا من الكميات؛ لا شحن أو طباعة أو إلغاء فعلي |
| الإعلانات | [Amazon Ads API](https://advertising.amazon.com/about-api) | طلب واعتماد مستقلان؛ تفويض SP-API لا يثبت وصول Ads أو profile سعودي أو نوع تقرير بعينه | انتظار إثبات الترخيص وprofile والنطاق؛ لا تقارير أو حملات أو صرف |

تفصل [وثائق ترحيل الطلبات](https://developer-docs.amazon/sp-api/docs/orders-api-migration-guide) تغيّر PII والأسعار: الإصدار الجديد لا يحتاج RDT لحقول PII لكنه يحتاج الأدوار المناسبة، و`unitPrice` يمثل سعر الوحدة المعروض؛ لا يساوي صافي التحصيل أو الربحية. لا ننسخ شروط v0 آليًا. أعلنت Amazon إزالة عمليات القراءة القديمة في 27 مارس 2027، ولذلك بُني المثال على الإصدار الجديد. [إعلان الإصدار](https://developer-docs.amazon/sp-api/changelog/new-introducing-the-orders-api-v2026-01-01).

## شكل الإدخال وحدوده

المصدر البنيوي هو [نموذج Amazon الرسمي المثبت](https://github.com/amzn/selling-partner-api-models/blob/10eac466f123c27de317e8a60c206f631ac779a6/models/orders-api-model/orders_2026-01-01.json)، بإصدار `2026-01-01`، وSHA-256 `9910e2438296980eb74201e63a5ce31c946590303b7e0a1daba264a426ee13a8`. لم تُضمّن استجابات عملاء أو نسخة من النموذج في المستودع.

أضيف لاحقًا [مسار قراءة العينة الرسمية](OFFICIAL-READ-AMAZON.md) استجابةً لمراجعة الإدارة: إسقاط صغير من مثال `getOrder` المنشور، بعد استبدال الهويات والعنوان وإزالة بيانات المشتري والتسليم. يبقى سوق المصدر UK وعملته GBP كما نُشرا. مشتق سعودي مستقل وموسوم اصطناعيًا يختبر مسار SAR دون ادعاء وجود عينة سعودية رسمية أو حساب متصل. تحفظ [خريطة المنشأ](../../backend/tests/fixtures/marketplace_hub/amazon/PROVENANCE.json) روابط المصدر والتجزئات والتغييرات الدقيقة.

`synthetic_payload()` يعيد غلاف ميزان المعلن `simulation=mezan.amazon-sa.v1` مع `api_version` و`response.order` على شكل `getOrder`، ومجموعة `synthetic_evidence` مستقلة. يتضمن المثال طلبًا وسطرًا وSKU اصطناعية، كمية وحدتين، وخيار اللون أزرق. خيارات المثال وكميات الإلغاء والمرتجع وعملة المثال أدلة محاكاة وليست حقولًا إضافية من Amazon. غياب دليل كمية لا يتحول إلى صفر. يرفض `normalize()` استجابة غير مغلفة بهذه العلامة.

تُقرأ هوية الطلب والسطر وSKU وطابع التحديث وكميات التنفيذ وسعر الوحدة من الحقول المتناظرة. ASIN لا يثبت هوية عرض البائع؛ لذلك تبقى `listing_id` و`variant_id` غير معلومتين بدل اختلاق علاقة. غياب السعر يبقى `null`. لا تُحلّل أسماء المنتجات لاستخراج خيارات. طلب المشتري إلغاءً لا يُعامل كإلغاء منفذ.

حالات المثال: `baseline`، `split_shipment`، `shipped`، `cancelled`. لا يوجد status للمرتجع داخل enum تنفيذ طلب Amazon؛ اختبار المرتجع الجزئي في النواة يستخدم حدثًا اصطناعيًا مستقلًا. الربط الحي للمرتجعات والاستبدالات، تفاصيل الحزم والتتبع، أهلية Easy Ship وFBA، أدوار البائع، والفواتير والتسويات والربح ما زال ينتظر التأهيل والأدلة. لا تُنقل كميات FBA إلى مصدر الرصيد المشترك.

لا يتضمن هذا الملف HTTP client أو قراءة أسرار أو جدولة أو retries حية. عند اعتماد النقل لاحقًا يجب تثبيت استراتيجية الصفحات والنافذة الزمنية، احترام معدل العملية واستجابة 429، وإعادة المحاولة بحدود وتراجع زمني، ثم إدخال القراءة في staging مع منع التكرار قبل أي تأهيل للمسار التشغيلي.

## دليل الاختبار

من جذر المستودع مع `PYTHONPATH=backend`:

```text
python -m pytest backend/tests/test_marketplace_hub_amazon.py -q
```

اجتازت النسخة الأولى 37 حالة: هويات السطر والخيار، الشحن الجزئي، الإلغاء، فصل FBA، الحالة المجهولة، السعر المفقود، الطوابع الزمنية، الأعداد والعملة، غياب دليل المرتجع، ازدواج السطر، عدم تعديل الإدخال، وعدم ادعاء واجهة مرتجع غير موثقة. فحوص التزامن ومنع آثار العمليات الفعلية تقع في نواة staging واختبارات التكامل المشتركة.

تحقق القراءة من العينة الرسمية عبر النقل الوهمي:

```text
python -m pytest --noconftest backend/tests/test_marketplace_hub_official_amazon.py -q
```

اجتازت 52 حالة، تشمل إبقاء السوق والعملة والحقول الناقصة على حقيقتها، منع تحويل المثال البريطاني إلى staging سعودي، الإثراء الاصطناعي الصريح، حدود النقل والاستجابة وأخطاء التفويض و429، واختبارًا يمنع فتح socket. لا تمثل هذه النتائج تأهيلًا حيًا.
