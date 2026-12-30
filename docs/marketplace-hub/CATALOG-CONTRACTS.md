# عقود معاينة القوائم السعودية — #2677

تنفذ هذه الدفعة توجيه الإدارة
[8236853840](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8236853840)
بعد القبول المرحلي عند `a47565ac0baa5364377db98be4cfd829ccc58c55`.
الدالة نقية؛ مخرجاتها مسودة canonical للمقارنة، ولا تنتج طلب HTTP أو payload
إرسال صالحًا للمنصة. لا شبكة أو حسابات أو مفاتيح أو قاعدة بيانات أو مخزون
أو حجز أو كتابة مالية. تبقى `sendable=false, operational_effect=false,
authorization_proven=false` حتى عندما يكون الإجراء الاصطناعي create أو update.

## المراجع الرسمية العامة وحدود البلد

| القناة | العقد الحالي ومراجع السعودية | ما لم يثبت |
|---|---|---|
| Amazon.sa | [Listings Items v2021-08-01 / putListingsItem](https://developer-docs.amazon/sp-api/reference/putlistingsitem)، و[Product Type Definitions v2020-09-01](https://developer-docs.amazon/sp-api/reference/getdefinitionsproducttype)، و[SA = A17E79C6D8DWNP](https://developer-docs.amazon/sp-api/docs/store-identifiers) ضمن منطقة EU | مخطط فئة البائع والسوق الحالي، قيود البيع، تعيين GTIN أو إعفاء البائع/العلامة/الفئة، التفويض الفعلي |
| Noon KSA | [Content UpsertProduct / content/v1](https://noon-docs.noonpartners.dev/docs/api-reference/content/content-service-upsert-product.md)، و[تعريف Content API](https://noon-docs.noonpartners.dev/docs/content/content-api.md)، و[FBPI product-inventory: الإنشاء والتسعير والمخزون منفصلة مع country_code=sa](https://noon-docs.noonpartners.dev/docs/fbpi/setup/product-inventory.md) | تأهيل المشروع السعودي وفئة البائع والمنح؛ اكتمال العرض ومراجعة الصور وQC الفعلية. Content API وحده ليس إثبات نشر عرض سعودي كامل |
| Trendyol KSA | [International Product Create V2](https://developers.trendyol.com/v3.0/docs/product-create-v2)، و[Approved Product Update V2](https://developers.trendyol.com/v3.0/docs/product-update-approved-product-v2)، و[SA storefront / GULF](https://developers.trendyol.com/v3.0/docs/5-regions-and-store-front-codes) | مخطط الفئة والسمات/قيمها وعلامة البائع، contentId، الصور ومراجعتها، التفويض والقبول النهائي |

تثبت `catalog_contracts.py` روابط المراجع ونسخ APIs ودليل البلد لكل مصدر؛
هذه ليست نسخة مولدة من SDK أو مخطط فئة رسمي. `schema_status` و
`authorization_status` يبقيان `unproven`. لا تؤخذ متطلبات تركيا بوصفها
متطلبات السعودية، ولا يستخدم [Product V1 المتقاعد منذ 15 أكتوبر 2026](https://developers.trendyol.com/v3.0/docs/2-product-create).
مجرد وجود توثيق عام لا يثبت منح حساب ميزان أو قدرة كتابة فيه.

### Amazon

ينشئ `putListingsItem` قائمة أو يستبدل محتواها الكامل. يلزم productType
ومتطلبات السوق والبائع؛ لا تُنسخ أسماء خصائص فئة أو افتراضات مخطط أمريكي
إلى السعودية. مخططات PTD ديناميكية ومحددة بالبائع والسوق، وقد تختلف متطلبات
LISTING عن المنتج فقط أو العرض فقط. تدعم الوثائق أيضًا المعاينة الرسمية،
لكن هذه الدفعة لا تتصل حتى بوضع `VALIDATION_PREVIEW`.
راجع [سير بناء القوائم](https://developer-docs.amazon/sp-api/docs/building-listings-management-workflows-guide).

يشترط الإعفاء دليلًا خاصًا بنطاقه؛ لا تُحوّل عبارة «لا يوجد GTIN» إلى إعفاء.
يوضح [علاج غياب المعرّف](https://developer-docs.amazon/sp-api/docs/troubleshoot-feeds-api)
مسار GTIN أو العلامة المعتمدة للإعفاء مع خاصيته. إثبات الإعفاء في اختباراتنا
منشأ وموسوم اصطناعيًا، وليس اعتماد Amazon سعوديًا. كما أن تعديل صور Amazon
قد يؤثر عالميًا على ASIN؛ لا تضمن [أسئلة القوائم](https://developer-docs.amazon/sp-api/docs/listings-apis-faq)
عزل الصورة للسوق لمجرد تمرير marketplaceId. تظل أهلية الصور مجهولة هنا.

### Noon

أثبت التوثيق الحالي أن Content API موجود ويقرر الإنشاء أو التحديث بواسطة
`partner_sku`. لا يصح وصف المسار العام بأنه يدوي فقط. يربط دليل FBPI بين
الخيار اليدوي وContent API صراحةً؛ هذا لا يجعل منح FBPI مساوية لمنح المحتوى.
حزمة CSV المحلية التي يفحصها مالك التكامل ليست موصل Content API آخر ولا
دليل صلاحية سعوديًا، ولا تستوردها هذه الدوال أو تعيد إنشاءها.

المحتوى يستخدم SKU المتغير والفئة والعلامة والصور والسمات؛ التسعير بحسب
البلد والمخزون بحسب المستودع عمليتان منفصلتان. لا نضع سعرًا أو مخزونًا
مخترعًا في UpsertProduct. يشرح [مسار اكتمال المحتوى والصور وQC](https://noon-docs.noonpartners.dev/docs/content/guides/go-live.md)
لماذا لا تكفي استجابة HTTP ناجحة لقبول المنتج. ويوضح
[إنشاء SKU من لوحة نون](https://supportagent.noon.partners/portal/en/kb/articles/single-sku-creation)
الباركود والسعر وفرق FBP/FBN؛ اللوحة ليست دليلًا على نفس عقد API أو منحها.
تبقى الفئة الفعلية والعرض السعودي ومراحله غير مؤهلة للإرسال هنا.

### Trendyol

المصدر هو قسم International Product V2، مع `storeFrontCode=SA`؛ يدعم
النص العربي في storefront السعودي. الفئة والعلامة وسمات الفئة وقيمها تحتاج
اكتشافًا مؤهلًا، لا نقل نموذج تركي. barcode مطلوب؛ لا يوجد في المصادر التي
راجعتها آلية إعفاء عامة تقابل إعفاء Amazon. يسمح العقد بباركود غير GTIN،
فيعرض نوعه `barcode` صراحةً بدل تسميته GTIN. للسعودية قيم VAT المعلنة 0 أو15،
ولا يُستخدم مثال VAT تركي. السعر المشطوب يجب ألا يقل عن سعر البيع.

قائمة معتمدة لا تسمح بتغيير categoryId/brandId/productMainId أو سمات
slicer/varianter مثل أي تحديث عام. يحفظ المخطط الاصطناعي أسماء السمات غير
القابلة للتغيير، ويتطلب تعديل المحتوى المعتمد contentId معلومًا. تحديثات
المحتوى والمتغيرات والأسعار/المخزون ليست عملية واحدة. فحص أبعاد الصور
وصلاحيتها الفعلية ومراجعة batch لم يحدث، ولا يُدّعى نجاحه من صيغة URL.

## عقد الدالة والمدخلات

`plan_listing(channel, product, approved_channel_context, existing_listing, availability)`
يعيد: `identity,action,intended_action,status,desired,existing,diff,requirements,
evidence,blockers,contract` وأعلام العزل الثابتة. الإجراء واحد من
`create/update/unchanged/held`. يبقى `intended_action` والفارق مرئيين عندما
يوقف نقص الدليل الإجراء. `proved_synthetic` يؤهل **مسودة المقارنة فقط**، ولا
يعني استيفاء مخطط المنصة أو جاهزية إرسال. كل متطلبات native غير المثبتة
تظل في `contract.unproven_fields` وحالة المخطط والتفويض.

- المنتج يحمل `synthetic=true` وهوية داخلية وSKU وخيارًا وخيارات معلومة،
  ونوع `single/bundle` وتعريف المكونات `component_sku,units_per_product`.
- السياق المعتمد يحمل `source=synthetic_channel_context` ونسخة العقد وبلد SA.
  يربط scope القناة والبائع والمنتج وsource_sku والخيار وخياراته، ثم يحدد
  mapping.sku للقناة. لا مطابقة احتياطية بالاسم أو SKU مع خيار مجهول.
- الفئة تحمل مخططًا **اصطناعيًا معلنًا**: `synthetic,complete,version,
  required_attributes,immutable_attributes`. غياب القائمة المطلوبة لا يعني
  `[]` ولا مخططًا فارغًا صالحًا. هذا فحص حضور متطلبات مسودة معلومة، وليس
  تنفيذ JSON Schema الرسمي أو إثبات شروطه الديناميكية.
- `overrides` يخصص عنوانًا ووصفًا وصورًا وسعرًا وعلامة ومعرّفًا لكل قناة،
  دون الكتابة فوق مصدر المنتج. الحقل المفقود أو override بقيمة null يظل
  مجهولًا؛ لا توجد قيمة native افتراضية أو تعويض عن نقصها.
- المعرّف `gtin/exemption/barcode` يحمل value وevidence_id. دليل السياق
  `verified_synthetic` مربوط بالقناة والبائع والمنتج والخيار والبلد والعلامة
  والفئة والنوع والقيمة. check digit صحيح وحده لا يثبت تعيين GS1. لا يُقبل
  إعفاء عام غير موثق لقناة أخرى. كل هذا دليل محاكاة فقط.
- `provider_fields` يثبت marketplace/productType لـAmazon، وsa وفصل المحتوى
  عن العرض لنون، وSA/model/brand/VAT/list_price لـTrendyol. هذه حقول مسودة
  وتوثيق mapping، وليست جسم طلب native. الحالات والحقول الناقصة معلقة.
- `existing_listing=None` مجهول، فلا يُعتبر قائمة غير موجودة. create يحتاج
  `synthetic=true,observed=true,exists=false` وهوية مطابقة صراحةً. وجود قائمة
  يحتاج snapshot كاملًا للحقول المدارة؛ لا يُخترع حذف من غياب الحقل.
  التغيير في مرجع دليل المعرّف وحده لا يعد تغييرًا في القائمة.

`desired` يدير 13 حقلًا: `sku,variant_id,options,category_id,brand,title,
description,images,price,identifier,attributes,quantity,provider_fields`.
`diff` يبين الحقل والقيمتين قبل/بعد فقط؛ ليست قائمة PATCH صالحة للإرسال.
`requirements` يفصل `proved_synthetic/unknown/unproven/not_applicable`.
المبالغ سلاسل عشرية بالريال؛ الصور مراجع HTTPS تُعرض نصًا ولا تُحمّل.

## مصدر المتاح المشترك

المنسق وحده يبني `availability` من مصدر اصطناعي واحد:
`source=synthetic_shared_net_atp, already_net=true, safety_stock_applied=true`،
مع generation وربط المنتج والخيار وavailable_to_promise وoffer_quantity
وصفوف `component_sku,units_per_product,net_available_after_safety`.

يستهلك المخطط `offer_quantity` المعلوم فقط بعد تحقق أنه لا يتجاوز السقف.
يتحقق أيضًا أن السقف نفسه لا يتجاوز `net//units` لكل مكوّن؛ لا يشتق مصدرًا
جديدًا أو يطرح الأمان ثانيةً. المكوّن المجهول يبقي الكمية مجهولة، ولا يوجد
قص صامت للكمية المطلوبة. الصفر المصرح به معلوم ويختلف عن null.
يمنع أي إشارة مخزون منصة من دخول هذه الكمية. لا تُجمع أرصدة سلة وERP.

المخطط لا يخصص المكونات ولا يقرر توزيع المصدر المشترك بين عدة قوائم؛ يحفظ
المنسق سياق المتاح مرة واحدة لكل حالة ويتحقق من مجموع عروض المنتج والطقم.
كذلك تكرار الاستدعاء النقي يعيد الخطة نفسها دون إنشاء قائمة أصلًا؛ سجل
معاينة الطلبات وهوية منع التكرار الدائمة يملكهما المنسق. هذه الدالة وحدها
ليست ضمانًا ضد إعادة نشر قائمة حية.

## التحقق وحدود الإصدار

الأمر الضيق، بلا مزود أو Mongo:

```powershell
$env:PYTHONPATH='backend'
.venv/Scripts/python -m pytest --noconftest backend/tests/test_marketplace_hub_catalog.py -q --tb=short
```

يشمل الإنشاء والتحديث وعدم التغيير للقنوات الثلاث، عزل تعطل قناة، ثبات
الإعادة وعدم تغيير المدخلات، دليل المعرف والإعفاء، السعر والصور والفئة
والخيارات، حدود ATP والمكونات المشتركة والطقم، المعطيات المجهولة، وقواعد
تحديث Trendyol المعتمد. أدلة الدمج والواجهة وسجل المعاينة يثبتها المنسق على
SHA التالي؛ لا تُستبدل بهذه الفحوص الضيقة.

قبل الإرسال لاحقًا يلزم تأهيل مخطط الفئة الفعلي للبلد والبائع وقيود العلامة
والمعرّف/الإعفاء والصور، التحقق الخاص من المنح القائمة، ربط المصدر التشغيلي
للمخزون وكاتبه، اعتماد كل endpoint وطريقة update ونطاق الصور، متابعة قبول
المنصة ورفضها واستئناف آمن. لا تغيير في هذه الدفعة لبوابات الشبكة أو المنح
أو المفاتيح أو الإنتاج أو الدمج أو النشر أو الصرف.
