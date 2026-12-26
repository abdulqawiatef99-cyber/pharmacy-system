"""نصوص رسائل الرفض التي يقرأها البائع: نص واحد لكل حالة، في مكان واحد، عربي وإنجليزي.

Why here: the same refusal used to be typed inline in a dozen files, so the same condition
reached the counter in three different sentences, and one of them said «مفيش». Every screen
message now has a key; the code raises `Conflict(msg("sale.qty_invalid"))` and never types the
sentence again. Words follow docs/GLOSSARY.md (فصحى مبسطة: «اختر»، «لا يوجد»، «إلى»، «الخزينة»،
«الشيفت»), and each message names the screen and the next step.

The English text is the second half of every entry: the program is sold to other pharmacies, and
the dictionary is the one place a translation can be checked against the Arabic.
"""
from __future__ import annotations

import re
import string

MESSAGES: dict[str, dict[str, str]] = {
    # ------------------------------------------------------------------ البيع والدفع
    # ------------------------------------------------------------------ فاتورة الشراء: ضريبة الأصناف
    "purchase.vat_button_off": {
        "ar": "زر ضريبة الأصناف مقفول من الإعدادات",
        "en": "The VAT on the items button is switched off in the settings",
    },
    "purchase.vat_no_rate": {
        "ar": "لا يوجد سطر عليه نسبة ضريبة: حدّد نسبة الصنف من بطاقة الصنف أولًا",
        "en": "No line carries a tax rate: set the item's rate on its card first",
    },
    "purchase.nothing_to_undo": {
        "ar": "لم تُكتب ضريبة بالزر على هذه الفاتورة",
        "en": "The button has written no tax on this invoice",
    },
    "purchase.vat_total_mismatch": {
        "ar": "إجمالي الضريبة المسجَّل على الفاتورة ({stored} ج) لا يساوي ضريبة سطورها ({lines} ج): اضغط «ضريبة الأصناف» من جديد أو «تراجع»، ثم اعتمد الفاتورة",
        "en": "The invoice's stored VAT total ({stored} EGP) does not match the tax on its lines ({lines} EGP): press VAT on the items again or Undo, then approve the invoice",
    },
    "sale.amount_positive": {
        "ar": "اكتب مبلغًا أكبر من صفر",
        "en": "Enter an amount greater than zero",
    },
    "sale.payment_method": {
        "ar": "طريقة الدفع غير صحيحة: اختر طريقة الدفع من القائمة",
        "en": "Payment method is not valid: choose a payment method from the list",
    },
    "sale.payment_channel_missing": {
        "ar": "وسيلة الدفع غير موجودة: اختر الجهاز أو المحفظة من القائمة، أو أضفها من «البرنامج والنسخ الاحتياطي ← أجهزة البطاقات وطرق التحويل»",
        "en": "Payment channel not found: choose the device or wallet from the list, or add it in Program and backup → Card devices and transfer methods",
    },
    "sale.payment_negative": {
        "ar": "مبلغ الدفع لا يكون بالسالب: صحّح المبلغ",
        "en": "A payment amount cannot be negative: correct the amount",
    },
    "sale.payment_over_total": {
        "ar": "المدفوع بالبطاقة أو التحويل أكبر من إجمالي الفاتورة ({total} ج): راجع مبالغ البطاقة والتحويل والمتبقي على العميل",
        "en": "The card or transfer amount is larger than the invoice total ({total} EGP): check the card and transfer amounts and what the customer still owes",
    },
    "sale.payment_total_mismatch": {
        "ar": "مجموع الدفع لا يساوي إجمالي الفاتورة: المدفوع نقدي {cash} ج والمطلوب نقدي {required} ج. صحّح المبالغ",
        "en": "The payment total does not equal the invoice total: {cash} EGP was paid in cash and {required} EGP is required in cash. Correct the amounts",
    },
    "sale.change_invalid": {
        "ar": "الباقي غير صحيح: اكتب مبلغًا من صفر إلى المدفوع نقدي",
        "en": "Change is not valid: enter an amount from zero up to the cash paid",
    },
    "sale.manual_rounding_cash_only": {
        "ar": "التقريب اليدوي على الدفع النقدي فقط: أزل التقريب، أو حوّل الباقي إلى نقدي",
        "en": "Manual rounding applies to the cash payment only: remove the rounding, or give the change in cash",
    },
    "sale.cart_empty": {
        "ar": "الفاتورة فارغة: أضف صنفًا واحدًا على الأقل قبل البيع",
        "en": "The invoice is empty: add at least one item before selling",
    },
    "sale.invoice_not_found": {
        "ar": "الفاتورة غير موجودة: ابحث عنها في «فواتير البيع» وحدّث الشاشة",
        "en": "Invoice not found: find it in Sales invoices and refresh the screen",
    },
            "sale.invoice_void": {
        "ar": "الفاتورة ملغاة: لا يمكن تنفيذ العملية عليها",
        "en": "The invoice is voided: this operation cannot be done on it",
    },
    "sale.invoice_changed": {
        "ar": "عُدّلت الفاتورة أثناء الإتمام: حدّث الشاشة وراجع الأصناف ثم أتمم البيع",
        "en": "The invoice changed while completing: refresh the screen, check the items, then complete the sale",
    },
    "sale.invoice_open_by_other": {
        "ar": "هذه الفاتورة مفتوحة باسم شخص آخر: اطلب منه إغلاقها، أو افتح فاتورة جديدة باسمك",
        "en": "This invoice is open under someone else's name: ask them to close it, or open a new invoice of your own",
    },
    "sale.invoice_type_invalid": {
        "ar": "نوع الفاتورة غير صحيح: افتح الشاشة من «فواتير البيع»",
        "en": "Invoice type is not valid: open the screen from Sales invoices",
    },
    "sale.branch_required": {
        "ar": "لا يوجد فرع محدد: اختر الفرع من أعلى الشاشة",
        "en": "No branch selected: choose the branch at the top of the screen",
    },
    "sale.warehouse_unknown": {
        "ar": "المخزن غير معروف: اختر المخزن من قائمة المخازن",
        "en": "Unknown warehouse: choose the warehouse from the warehouse list",
    },
    "sale.warehouse_change_with_items": {
        "ar": "لا يمكن تغيير المخزن وفاتورة البيع بها أصناف: أزل الأصناف أولًا ثم غيّر المخزن",
        "en": "The warehouse cannot change while the invoice has items: remove the items first, then change it",
    },
    "sale.client_ref_invalid": {
        "ar": "مرجع الفاتورة غير صحيح: أعد فتح شاشة البيع وابدأ البيع من جديد",
        "en": "The invoice reference is not valid: reopen the sale screen and start the sale again",
    },
    "sale.qty_invalid": {
        "ar": "الكمية غير صحيحة: اكتب عددًا صحيحًا أكبر من صفر",
        "en": "Quantity is not valid: enter a whole number greater than zero",
    },
    "sale.item_not_found": {
        "ar": "الصنف غير موجود: امسح الباركود مرة أخرى أو اختر الصنف من قائمة الأصناف",
        "en": "Item not found: scan the barcode again or choose the item from the item list",
    },
    "sale.stock_gone": {
        "ar": "الكمية لم تعد متاحة (ربما بيعت من شاشة أخرى): حدّث الشاشة وقلّل الكمية",
        "en": "That quantity is no longer available (it may have sold on another screen): refresh and reduce the quantity",
    },
    "sale.lot_no_date": {
        "ar": "بلا تاريخ",
        "en": "no date",
    },
    "sale.lot_short": {
        "ar": "صلاحية {day} متاح منها {free} فقط: قلّل الكمية، أو اجعل الباقي في سطر ثانٍ من صلاحية أخرى",
        "en": "Only {free} are available of expiry {day}: reduce the quantity, or put the rest on a second line from another expiry",
    },
    "sale.lot_gone": {
        "ar": "لم يتبقَّ من صلاحية {day} ما يُباع (ربما بيعت من شاشة أخرى): اختر صلاحية أخرى من السطر",
        "en": "Nothing is left to sell of expiry {day} (it may have sold on another screen): choose another expiry on the line",
    },
    "sale.lot_expired": {
        "ar": "صلاحية {day} انتهت ولا تُباع: اختر صلاحية أخرى من السطر",
        "en": "Expiry {day} has passed and is not sold: choose another expiry on the line",
    },
    "sale.lot_recalled": {
        "ar": "صلاحية {day} من تشغيلة عليها منشور سحب مؤكد ولا تُباع: اختر صلاحية أخرى من السطر",
        "en": "Expiry {day} is from a batch under a confirmed recall and is not sold: choose another expiry on the line",
    },
    "sale.lot_unknown": {
        "ar": "الصلاحية المختارة غير صحيحة: افتح القائمة من السطر واختر من جديد",
        "en": "The chosen expiry is not valid: open the list on the line and choose again",
    },
    "sale.lot_service": {
        "ar": "هذا الصنف خدمة وليس له صلاحية: أكمل البيع كما هو",
        "en": "This item is a service and has no expiry: go on with the sale as it is",
    },
    "sale.lot_hospital": {
        "ar": "فاتورة مخزن المستشفى تُباع من الأقرب صلاحية دائمًا: أكمل البيع كما هو",
        "en": "An invoice of the hospital's store always sells the nearest expiry: go on with the sale as it is",
    },
    "sale.lines_lot": {
        "ar": "{name}: الصلاحية المختارة {day} لم تعد تكفي أو انتهت: اختر صلاحية أخرى من السطر ثم أتمم البيع",
        "en": "{name}: the chosen expiry {day} is no longer enough or has passed: choose another on the line, then complete the sale",
    },
    "sale.lot_passed_over": {
        "ar": "بيع من صلاحية {day} باختيار {who}، وكان الأقرب {nearest}",
        "en": "Sold from expiry {day}, chosen by {who}; the nearest was {nearest}",
    },
    "sale.box_expired": {
        "ar": "العلبة الممسوحة انتهت صلاحيتها ({day}) ولا تُباع: ضعها جانبًا وامسح علبة أخرى",
        "en": "The scanned box has expired ({day}) and is not sold: put it aside and scan another box",
    },
    "sale.box_recalled": {
        "ar": "العلبة الممسوحة من تشغيلة {batch} وعليها منشور سحب مؤكد ولا تُباع: ضعها جانبًا وراجع تنبيهات السحب",
        "en": "The scanned box is from batch {batch}, which is under a confirmed recall, and is not sold: put it aside and check the recall alerts",
    },
    "sale.box_not_in_stock": {
        "ar": "العلبة الممسوحة صلاحيتها {day}، ولا يوجد في الرصيد بهذا التاريخ: سُجّلت من الأقرب صلاحية",
        "en": "The scanned box expires {day}, and the stock holds none with this date: it was taken from the nearest expiry",
    },
    "sale.box_two_prices": {
        "ar": "العلبة الممسوحة صلاحيتها {day}، وفي الرصيد منها بأكثر من سعر: اختر سعر العلبة التي في يدك",
        "en": "The scanned box expires {day}, and the stock holds it at more than one price: choose the price of the box in your hand",
    },
    "sale.line_price_invalid": {
        "ar": "سعر العلبة غير صحيح: اكتب سعرًا أكبر من صفر بالجنيه والقرش",
        "en": "The price of the box is not valid: enter a price above zero, in pounds and piasters",
    },
    "sale.line_price_hospital": {
        "ar": "فاتورة مخزن المستشفى تُباع بالسعر المسجل لأن المطالبة تُحسب منه: أكمل البيع كما هو",
        "en": "An invoice of the hospital's store sells at the registered price, for the claim is counted from it: go on with the sale as it is",
    },
    "sale.line_price_above": {
        "ar": "السعر {price} ج أعلى من السعر المسجل {was} ج: اكتب السبب لتأكيده (مثال: سعر جديد لم يُسجَّل بعد)",
        "en": "The price {price} EGP is above the registered price {was} EGP: write the reason to confirm it (for example: a new price not registered yet)",
    },
    "sale.line_price_below_cost": {
        "ar": "السعر يخلّي {name} تحت التكلفة، والبيع بخسارة ممنوع لأي حد: اكتب سعرًا أعلى",
        "en": "The price takes {name} below cost, and selling at a loss is refused for everyone: enter a higher price",
    },
    "sale.line_price_least": {
        "ar": " (أقل سعر للعلبة {price} ج)",
        "en": " (the lowest price of a box is {price} EGP)",
    },
    "sale.line_price_notice": {
        "ar": "سعر تغيّر داخل فاتورة {no}",
        "en": "A price changed inside invoice {no}",
    },
    "sale.line_not_found": {
        "ar": "السطر غير موجود في الفاتورة: حدّث الشاشة واختر الصنف من جديد",
        "en": "Line not found on the invoice: refresh the screen and pick the item again",
    },
    "sale.lines_unavailable": {
        "ar": "{names}: الكمية غير متاحة أو بدون سعر. عدّل السطر ثم أتمم البيع",
        "en": "{names}: the quantity is not available, or there is no price. Correct the line, then complete the sale",
    },
    "sale.lines_no_price": {
        "ar": "الفاتورة فيها صنف بدون سعر جمهور: اطلب من المالك أو المدير أن يكتب سعره في بطاقة الصنف (أو في سطر فاتورة الشراء)، ثم أتمم البيع. الصنف الذي يُباع مجانًا يُكتب سعره صفرًا",
        "en": "The invoice has an item with no public price: ask the owner or a manager to set its price on the item card (or on the purchase invoice line), then complete the sale. An item given away free is saved with a price of zero",
    },
    "sale.price_changed": {
        "ar": "تغيّر السعر أثناء الإتمام: راجع الفاتورة ثم أتمم البيع",
        "en": "A price changed while completing: check the invoice, then complete the sale",
    },
    "sale.contract_discount_changed": {
        "ar": "تغيّر خصم التعاقد على هذه الفاتورة: راجع الإجمالي الجديد ثم أتمم البيع",
        "en": "The contract discount changed on this invoice: check the new total, then complete the sale",
    },
    "sale.contract_discount_changed_exchange": {
        "ar": "تغيّر خصم التعاقد على فاتورة الاستبدال: راجع الإجمالي الجديد",
        "en": "The contract discount changed on the exchange invoice: check the new total",
    },
    "sale.discount_pct_invalid": {
        "ar": "نسبة الخصم غير صحيحة: اكتب نسبة من 0 إلى 100",
        "en": "Discount percentage is not valid: enter a percentage from 0 to 100",
    },
    "sale.discount_amount_invalid": {
        "ar": "مبلغ الخصم غير صحيح: اكتب مبلغًا بالقرش",
        "en": "Discount amount is not valid: enter an amount in piastres",
    },
    "sale.discount_both": {
        "ar": "خصم الفاتورة إما مبلغ أو نسبة، لا الاثنان: امسح أحدهما",
        "en": "An invoice discount is either an amount or a percentage, not both: clear one of them",
    },
    "sale.discount_limit": {
        "ar": "الخصم المسموح لك {limit}% فقط والمطلوب {asked}%: اطلب من المالك أو المدير الموافقة برقمه السري",
        "en": "Your discount limit is {limit}% and {asked}% was requested: ask the owner or the manager to approve with his PIN",
    },
    "sale.discount_limit_owner": {
        "ar": "الخصم المسموح لك {limit}% فقط والمطلوب {asked}%: اطلب من المالك الموافقة برقمه السري",
        "en": "Your discount limit is {limit}% and {asked}% was requested: ask the owner to approve with his PIN",
    },
    "sale.discount_below_cost": {
        "ar": "الخصم ينزل بالسعر عن التكلفة، والبيع بخسارة ممنوع لأي حد: قلّل الخصم إلى سعر التكلفة",
        "en": "The discount takes the price below cost, and selling at a loss is refused for everyone: reduce the discount to the cost price",
    },
    "sale.discount_at_cost_reason": {
        "ar": "الخصم يوصّل الصنف إلى سعر التكلفة بالضبط: اكتب سبب الخصم في خانة السبب",
        "en": "The discount takes the item to exactly the cost price: type the reason in the reason box",
    },
    "sale.line_below_cost": {
        "ar": "الخصم يخلّي {name} تحت التكلفة، والبيع بخسارة ممنوع لأي حد (أقل سعر مسموح هو سعر التكلفة)",
        "en": "This discount takes {name} below cost, and selling at a loss is refused for everyone (the lowest allowed price is the cost price)",
    },
    "sale.line_below_cost_contract": {
        "ar": "خصم التعاقد ينزل بـ{name} تحت التكلفة، وهو ممنوع: بِعه بدون التعاقد أو أزل الصنف",
        "en": "The contract discount takes {name} below cost, which is refused: sell it without the contract, or remove the item",
    },
    "sale.line_below_cost_max": {
        "ar": " أقصى خصم على الصنف {amount} ج",
        "en": " The largest discount on this item is {amount} EGP",
    },
    "sale.invoice_discount_over_value": {
        "ar": "خصم الفاتورة ({discount} ج) أكبر من قيمتها ({left} ج) بعد تعديل الأصناف: عدّل الخصم",
        "en": "The invoice discount ({discount} EGP) is larger than its value ({left} EGP) after changing the items: adjust the discount",
    },
    "sale.customer_not_found": {
        "ar": "العميل غير موجود: ابحث عنه في «العملاء» أو أضفه",
        "en": "Customer not found: find him in Customers, or add him",
    },
    "sale.collect_over_due": {
        "ar": "المبلغ أكبر من المستحق على العميل: اكتب المبلغ المستحق أو أقل (المستحق {due} ج)",
        "en": "The amount is larger than what the customer owes: enter the due amount or less ({due} EGP is due)",
    },
    "sale.collect_nothing_due": {
        "ar": "لا يوجد مبلغ مستحق على هذا العميل",
        "en": "This customer owes nothing",
    },
    "sale.credit_needs_customer": {
        "ar": "البيع الآجل يحتاج إلى عميل: اختر العميل أو غيّر طريقة الدفع",
        "en": "A credit sale needs a customer: choose the customer, or change the payment method",
    },
    "sale.credit_limit": {
        "ar": "المبلغ يتجاوز حد الآجل للعميل: قلّل الآجل أو حصّل الفرق نقدًا، أو ارفع الحد من صفحة العميل",
        "en": "The amount passes the customer's credit limit: reduce the credit, collect the difference in cash, or raise the limit on the customer page",
    },
    "sale.safety_pending": {
        "ar": "تنبيهات السلامة الدوائية تحتاج قرارًا قبل إتمام البيع: افتح كل تنبيه واختر القرار أو اكتب سبب التجاوز، ثم أتمم البيع",
        "en": "Drug safety alerts need a decision before completing the sale: open each alert, choose the decision or type the override reason, then complete the sale",
    },
    "sale.safety_reason_short": {
        "ar": "سبب الاستمرار قصير: اكتبه في {n} حروف على الأقل، ثم أتمم البيع",
        "en": "The reason for going on is too short: write at least {n} letters, then complete the sale",
    },
    "sale.patient_phone_required": {
        "ar": "صرف السودوإفيدرين يحتاج رقم الهاتف المحمول للمريض (11 رقمًا) في خانة بيانات المريض، للتحقق من عدم الصرف له خلال أسبوع",
        "en": "Dispensing pseudoephedrine needs the patient's mobile number (11 digits) in the patient box, to check it was not dispensed to him within a week",
    },
    "sale.one_patient_per_invoice": {
        "ar": "فاتورة السودوإفيدرين لمريض واحد: اكتب رقم الهاتف المحمول نفسه في كل خانات بيانات المريض، واجعل كل مريض في فاتورة مستقلة",
        "en": "A pseudoephedrine invoice is for one patient: type the same mobile number in every patient box, and give each patient his own invoice",
    },
    "sale.dispense_repeat": {
        "ar": "صُرفت نفس المادة لنفس المريض خلال الأيام السبعة الماضية: لا يُسمح بالصرف مرة أخرى قبل مرور أسبوع",
        "en": "The same substance was dispensed to this patient within the last seven days: it may not be dispensed again before a week",
    },
    "sale.keep_change_customer": {
        "ar": "لا يُترك الباقي رصيدًا إلا لعميل مسجل: اختر العميل من خانة العميل",
        "en": "Change is kept as credit only for a registered customer: choose the customer in the customer box",
    },
    "sale.keep_change_cash_only": {
        "ar": "لا يُترك الباقي رصيدًا إلا من دفع نقدي في الصيدلية: غيّر طريقة الدفع أو أعد الباقي نقدًا",
        "en": "Change is kept as credit only from a cash payment in the pharmacy: change the payment method, or give the change in cash",
    },
    "sale.keep_change_contract": {
        "ar": "عميل التعاقد لا يُترك له باقي رصيد؛ حسابه مطالبة التعاقد: أعد الباقي نقدًا",
        "en": "A contract customer cannot keep change as credit; his account is a contract claim: give the change in cash",
    },
    "sale.keep_change_house": {
        "ar": "هذا حساب الصيدلية نفسها: اختر العميل الحقيقي",
        "en": "This is the pharmacy's own account: choose the real customer",
    },
    "sale.keep_change_too_big": {
        "ar": "لا يُترك للعميل رصيد أكثر من {limit} ج، ولا يساوي المدفوع نقدًا: قلّل المبلغ الذي يُترك رصيدًا أو أرجعه نقدًا، وما زاد على هذا الحد يُسجل دفعة مقدمة من حساب العميل",
        "en": "Do not leave the customer credit of more than {limit} EGP, and never the whole cash paid: reduce the amount kept as credit or give it back in cash; anything above that is recorded as an advance payment from the customer's account",
    },
    "sale.return_parts_invalid": {
        "ar": "أجزاء المرتجع غير صحيحة: أعد تحميل شاشة «مرتجع واستبدال» ثم اختر الأصناف والكميات مرة أخرى",
        "en": "The return parts are not valid: reload the Return and exchange screen, then choose the items and quantities again",
    },
    "sale.return_reason": {
        "ar": "اكتب سبب المرتجع",
        "en": "Type the reason for the return",
    },
    "sale.return_items": {
        "ar": "اختر الأصناف والكميات المرتجعة",
        "en": "Choose the items and the quantities being returned",
    },
    "sale.return_qty_invalid": {
        "ar": "كمية المرتجع غير صحيحة: اكتب عددًا صحيحًا أكبر من صفر",
        "en": "Return quantity is not valid: enter a whole number greater than zero",
    },
    "sale.return_only_completed": {
        "ar": "المرتجع يكون من فاتورة مكتملة فقط",
        "en": "A return is only from a completed invoice",
    },
    "sale.return_restricted": {
        "ar": "هذا الصنف من قسم «{section}» ولا يُقبل إرجاعه ولا استبداله: اطلب من المالك أو المدير إدخال رقمه السري للموافقة",
        "en": "This item belongs to the «{section}» section and is neither returned nor exchanged: ask the owner or the manager to approve with his PIN",
    },
    "sale.return_max_qty": {
        "ar": "أقصى كمية يمكن إرجاعها من هذا السطر {qty}: قلّل الكمية",
        "en": "The most that can be returned from this line is {qty}: reduce the quantity",
    },
    "sale.refund_no_method": {
        "ar": "لا توجد طريقة لإرجاع المبلغ على هذه الفاتورة: راجع وسائل الدفع المسجلة عليها، أو اطلب من المالك",
        "en": "There is no way to give the money back on this invoice: check the payment methods recorded on it, or ask the owner",
    },
    "sale.refund_wallet_original": {
        "ar": "اختر المحفظة التي تم بها التحويل",
        "en": "Choose the wallet the transfer was made with",
    },
    "sale.refund_wallet_paid_with": {
        "ar": "اختر المحفظة التي تم بها دفع الفاتورة",
        "en": "Choose the wallet the invoice was paid with",
    },
    "sale.refund_account_needs_customer": {
        "ar": "الاسترداد على الحساب يحتاج إلى عميل: اختر العميل أو غيّر طريقة الاسترداد",
        "en": "A refund to the account needs a customer: choose the customer, or change the refund method",
    },
    "sale.refund_wallet_room": {
        "ar": "المبلغ المتاح للرد على المحفظة الأصلية {room} ج: قلّل مبلغ الرد أو أعد الباقي بطريقة أخرى",
        "en": "Only {room} EGP can go back to the original wallet: reduce the refund, or return the rest another way",
    },
    "sale.refund_card_amount": {
        "ar": "هذه الفاتورة لم تُدفع بالبطاقة بهذا المبلغ، فلا يمكن رد المبلغ عليها (الحد الأقصى {max} ج): قلّل المبلغ",
        "en": "This invoice was not paid by card for that amount, so it cannot be refunded to the card (at most {max} EGP): reduce the amount",
    },
    "sale.refund_credit_room": {
        "ar": "المبلغ المتاح للرد على حساب العميل {limit} ج: قلّل مبلغ الرد",
        "en": "Only {limit} EGP can go back to the customer's account: reduce the refund",
    },
    "sale.refund_transfer_unconfirmed": {
        "ar": "تحويل هذه الفاتورة لم يتأكد وصوله كاملًا، فلا يُرد {how} (الحد الأقصى {can} ج): أكّد وصول التحويل من صورة التحويل ثم أعد المحاولة",
        "en": "This invoice's transfer is not confirmed in full, so {how} cannot be refunded (at most {can} EGP): confirm the transfer from its photo, then try again",
    },
    "sale.refund_over_arrived": {
        "ar": "تحويل هذه الفاتورة لم يتأكد وصوله كاملًا، فلا يُرد أكثر مما وصل فعلًا وما على العميل منها (المتاح الآن {limit} ج): أكّد وصول التحويل من صورته ثم أعد المحاولة",
        "en": "This invoice's transfer is not confirmed in full, so no more can go back than what really arrived and what the customer owes on it ({limit} EGP left): confirm the transfer from its photo, then try again",
    },
    "sale.refund_changed_amount": {
        "ar": "تغيّر مبلغ الاسترداد بعد شاشة التأكيد (من {before} ج إلى {after} ج): راجع الأرقام وأعد التأكيد",
        "en": "The refund amount changed after the confirmation screen ({before} EGP became {after} EGP): check the figures and confirm again",
    },
    "sale.change_changed": {
        "ar": "تغيّر الباقي النقدي بعد شاشة التأكيد (من {before} ج إلى {after} ج): راجع الأرقام وأعد التأكيد",
        "en": "The cash change changed after the confirmation screen ({before} EGP became {after} EGP): check the figures and confirm again",
    },
    "sale.refund_method_changed": {
        "ar": "تغيّرت طريقة إرجاع المبلغ بعد شاشة التأكيد: راجع الأرقام وأعد التأكيد",
        "en": "The way the money goes back changed after the confirmation screen: check the figures and confirm again",
    },
    "sale.refund_original_limit": {
        "ar": "المبلغ المتاح على وسائل الدفع الأصلية {total} ج: {methods}. قلّل مبلغ المرتجع في «مرتجع واستبدال» ثم أعد المحاولة",
        "en": "The amount available on the original payment methods is {total} EGP: {methods}. Reduce the refund in «Returns and exchange», then try again",
    },
    # The refund-limit sentence lists the four payment methods in the pharmacy's own refund_order. Each item is
    # its own key so the sentence translates whole, and a method that took money and holds none now says so:
    # "wallet 0.00 (not approved yet)" is a different fact from "the wallet took nothing".
    "sale.method_card_pending": {"ar": "بطاقة {amount} (غير متاح الآن)", "en": "card {amount} (not available now)"},
    "sale.method_transfer_pending": {"ar": "محفظة {amount} (غير متاح الآن)", "en": "wallet {amount} (not available now)"},
    "sale.method_cash_pending": {"ar": "نقدي {amount} (غير متاح الآن)", "en": "cash {amount} (not available now)"},
    "sale.method_credit_pending": {"ar": "حساب العميل {amount} (غير متاح الآن)", "en": "customer account {amount} (not available now)"},
    "sale.method_card": {"ar": "بطاقة {amount}", "en": "card {amount}"},
    "sale.method_transfer": {"ar": "محفظة {amount}", "en": "wallet {amount}"},
    "sale.method_cash": {"ar": "نقدي {amount}", "en": "cash {amount}"},
    "sale.method_credit": {"ar": "حساب العميل {amount}", "en": "customer account {amount}"},
    "sale.list_separator": {"ar": "، ", "en": ", "},
    "sale.exchange_new_invoice": {
        "ar": "فاتورة الاستبدال تكون فاتورة جديدة: افتح فاتورة استبدال جديدة وأضف فيها أصناف البدل",
        "en": "An exchange invoice is a new invoice: open a new exchange invoice and add the replacement items",
    },
    "sale.exchange_same_branch": {
        "ar": "الاستبدال يتم في الفرع نفسه الذي بيعت فيه الفاتورة: انتقل إلى ذلك الفرع",
        "en": "An exchange is done in the branch the invoice was sold in: switch to that branch",
    },
    "sale.exchange_pharmacy_only": {
        "ar": "الاستبدال في الصيدلية فقط، وليس في فواتير التوصيل: أجرِ مرتجعًا ثم بيعًا جديدًا",
        "en": "An exchange is in the pharmacy only, not on delivery invoices: do a return, then a new sale",
    },
    "sale.exchange_same_customer": {
        "ar": "فاتورة الاستبدال تكون لنفس عميل الفاتورة الأصلية: اختر العميل نفسه",
        "en": "The exchange invoice is for the same customer as the original: choose that customer",
    },
    "sale.exchange_total_changed": {
        "ar": "تغيّر إجمالي فاتورة الاستبدال: راجع الأرقام ثم أعد التأكيد",
        "en": "The exchange invoice total changed: check the figures and confirm again",
    },
    "sale.exchange_split_changed": {
        "ar": "تغيّر توزيع مبلغ المرتجع: راجع الأرقام ثم أعد التأكيد",
        "en": "How the refund is split changed: check the figures and confirm again",
    },
    "sale.already_void": {
        "ar": "الفاتورة ملغاة بالفعل: لا يلزم إلغاء آخر",
        "en": "The invoice is already voided: no second void is needed",
    },
    "sale.void_same_day": {
        "ar": "إلغاء الفاتورة مسموح في نفس اليوم فقط: استخدم «مرتجع واستبدال» بدلًا من الإلغاء",
        "en": "A void is allowed on the same day only: use Return and exchange instead of a void",
    },
    "sale.void_has_returns": {
        "ar": "الفاتورة عليها مرتجع فلا يمكن إلغاؤها: أجرِ مرتجعًا للباقي بدلًا من الإلغاء",
        "en": "The invoice has a return on it and cannot be voided: return the rest instead of voiding",
    },
    "sale.not_a_delivery": {
        "ar": "هذه الفاتورة ليست توصيلًا: لا يمكن تسجيل تسليم مبلغ توصيل لها",
        "en": "This invoice is not a delivery: a delivery-cash handover cannot be recorded for it",
    },
    "sale.delivery_fee_invalid": {
        "ar": "رسوم التوصيل غير صحيحة: اكتب مبلغًا بالقرش من صفر إلى 1000 ج",
        "en": "Delivery fee is not valid: enter an amount in piastres from zero to 1000 EGP",
    },
    "sale.delivery_state_invalid": {
        "ar": "حالة التوصيل غير صحيحة: اختر «تم التسليم» أو «وصل المبلغ»",
        "en": "Delivery state is not valid: choose Delivered or Cash received",
    },
        "sale.delivery_state_taken": {
        "ar": "هذه الحالة مسجلة من قبل: حدّث الشاشة لترى الحالة الحالية",
        "en": "That state is already recorded: refresh the screen to see the current state",
    },
    # Review of 15/12/2026 (P1-1): the hand-in of an invoice that is not from the open shift asks first, with the
    # sale's date and the amount, instead of quietly adding the cash to the drawer that happens to be open now.
    "sale.old_delivery_confirm": {
        "ar": "فاتورة {sale_no} من خارج الشيفت المفتوح: {amount} ج هتتحسب على الخزينة المفتوحة الآن. راجع تاريخ البيع والمبلغ قبل ما تأكد",
        "en": "Invoice {sale_no} is not from the open shift: {amount} EGP will be counted in the drawer that is open "
              "now. Check the sale date and the amount before you confirm",
    },
    # Review of 15/12/2026 (P1-3): the cashier answered a question about a drawer that is no longer the one that
    # would receive the money. The lead-in says what actually happened, so the second question is not read as a
    # repeat of the first.
    "sale.old_delivery_drawer_changed": {
        "ar": "فاتورة {sale_no}: خزينة استلام المبلغ اتغيّرت بعد ظهور السؤال، و{amount} ج هتتحسب على الخزينة المفتوحة الآن. "
              "راجع الخزينة مرة أخرى قبل ما تأكد",
        "en": "Invoice {sale_no}: the drawer receiving the money changed after the question was shown, and {amount} EGP "
              "will be counted in the drawer that is open now. Check the drawer again before you confirm",
    },
    "sale.hospital_batch_no_cost": {
        "ar": "تشغيلة مخزن المستشفى هذه بلا تكلفة مسجلة، فلا يمكن بيعها: سجّل رصيدها بتكلفتها أولًا",
        "en": "This hospital-store batch has no cost recorded and cannot be sold: record its balance with its cost first",
    },
    "sale.hospital_branch_choose": {
        "ar": "اختر فرع المستشفى (شبين أو ميت خلف)",
        "en": "Choose the hospital branch (Shebin or Mit Khalaf)",
    },
    "sale.hospital_branch_no_customer": {
        "ar": "لا يوجد عميل مربوط بهذا الفرع: يربطه المالك من «مطالبة مستشفى نور الحكمة» ثم أعد المحاولة",
        "en": "This branch has no customer: set it in the Nour El Hekma hospital claim screen (needs the owner)",
    },
    "sale.hospital_customer_required": {
        "ar": "فاتورة مخزن المستشفى تكون على عميل مستشفى الحكمة (شبين أو ميت خلف): اختر العميل من خانة العميل",
        "en": "A hospital-store invoice is for the Nour El Hekma customer (Shebin or Mit Khalaf): choose the customer in the customer box",
    },
    # ---- مطالبة مستشفى نور الحكمة (M-109)
    "hikma.claim_issued": {
        "ar": "مطالبة هذه الفترة سُجلت من قبل (من {start} إلى {end} بإجمالي {total} ج): لا تُنتج مرة أخرى من تلقاء نفسها. اكتب سبب إعادة التوليد ثم اضغط «إعادة توليد المطالبة»، حتى لا تُخصم مرتجعاتها مرتين",
        "en": "This period's claim was already issued ({start} to {end}, total {total} EGP): it is not produced again by itself. Write the reason and press «Regenerate the claim», so its returns are not deducted twice",
    },
    "hikma.claim_earlier_than_issued": {
        "ar": "مطالبة الفترة من {asked_start} إلى {asked_end} أقدم من آخر مطالبة مسجلة للفرع، وأول مطالبة مسجلة بعدها من {start} إلى {end}: أعد توليد هذه المطالبة من {widen_from} واكتب السبب",
        "en": "The claim for {asked_start} to {asked_end} is earlier than the last claim issued for the branch; the first claim issued after it runs {start} to {end}: regenerate that claim from {widen_from}, and write the reason",
    },
    "hikma.claim_earlier_than_issued_too_long": {
        "ar": "مطالبة الفترة من {asked_start} إلى {asked_end} أقدم من آخر مطالبة مسجلة للفرع، وأول مطالبة مسجلة بعدها من {start} إلى {end}: توسيع هذه المطالبة لتبدأ من {widen_from} يتجاوز الحد الأقصى للمطالبة الواحدة (٣ شهور)، فالتوسيع غير ممكن. أطول توسيع ممكن يبدأ من {earliest}، والفترة السابقة له لا يمكن تغطيتها بمطالبة، والمطالبات التالية تُسجل بالترتيب من الأقدم للأحدث",
        "en": "The claim for {asked_start} to {asked_end} is earlier than the last claim issued for the branch; the first claim issued after it runs {start} to {end}: widening that claim to start at {widen_from} goes past the limit of one claim (three months), so that widening is not possible. The longest widening allowed starts at {earliest}; the period before it cannot be covered by any claim, and the next claims are recorded oldest first",
    },
    "hikma.claim_regen_reason": {
        "ar": "اكتب سبب إعادة توليد مطالبة سُجلت من قبل (٣ حروف على الأقل)",
        "en": "Write the reason for regenerating a claim that was already issued (at least 3 characters)",
    },
    "hikma.claim_regen_other": {
        "ar": "المطالبة المسجلة هذه لفترة أخرى (من {start} إلى {end}): إعادة التوليد تكون لنفس أيام المطالبة المسجلة، أو سجّل مطالبة جديدة للفترة المطلوبة",
        "en": "That issued claim is for another period ({start} to {end}): a regeneration corrects the issued claim's own days, or record a new claim for the period you want",
    },
    "hikma.claim_regen_overlap": {
        "ar": "التواريخ الجديدة تتقاطع مع مطالبة مسجلة أخرى (من {start} إلى {end}): كل مطالبة مسجلة لها أيامها وحدها. اختر فترة لا تتقاطع معها، أو سجّل مطالبة منفصلة لهذه الأيام",
        "en": "The new dates touch another issued claim ({start} to {end}): each issued claim keeps its own days. Choose a period that does not touch it, or record a separate claim for those days",
    },
    "hikma.claim_changed": {
        "ar": "أرقام المطالبة اتغيرت بعد ما عرضتها (الإجمالي الآن {now} ج): اعرضها مرة أخرى وراجعها، ثم سجّلها",
        "en": "The claim's figures changed after you looked at it (the total is now {now} EGP): show it again, check it, then record it",
    },
    "hikma.claim_fingerprint": {
        "ar": "اعرض المطالبة أولًا ثم سجّلها من نفس الشاشة",
        "en": "Show the claim first, then record it from the same screen",
    },
    "hikma.claim_gap": {
        "ar": "توجد {count} فاتورة للمستشفى في الأيام من {start} إلى {end}، بين آخر مطالبة مسجلة وبداية هذه الفترة، ولن تدخل في أي مطالبة: اجعل بداية الفترة {first_day}، ثم اعرض المطالبة وسجّلها",
        "en": "{count} of the hospital's invoices fall on {start} to {end}, between the last issued claim and the start of this period, and would be in no claim: start the period on {first_day}, then show the claim and record it",
    },
    "hikma.claim_period_open": {
        "ar": "الفترة لم تنتهِ بعد: يوم {to} لم ينتهِ، وأي فاتورة أو مرتجع بعده لن يدخل المطالبة. سجّل المطالبة بعد انتهاء اليوم",
        "en": "The period is still open: {to} has not ended yet, and any invoice or return after now would be left out of the claim. Record the claim after that day ends",
    },
    "hikma.customer_shared": {
        "ar": "الفرع {this} والفرع {branch} مربوطان بنفس العميل: فواتير هذا العميل ستُحسب مرتين، مرة في كل مطالبة. غيّر عميل أحد الفرعين من إعدادات المطالبة",
        "en": "The {this} branch and the {branch} branch are set to the same customer: that customer's invoices would be charged twice, once on each claim. Change one branch's customer in the claim settings",
    },
    "hikma.claim_regen_narrower": {
        "ar": "المطالبة المسجلة من {start} إلى {end}: إعادة توليدها بفترة أضيق تترك أيامًا خارج أي مطالبة وتمسح خصم مرتجع مسجل عليها. اجعل الفترة كما هي أو أوسع",
        "en": "The issued claim covers {start} to {end}: regenerating it with a narrower period leaves days in no claim and erases a reversal recorded on it. Keep that period, or make it wider",
    },
    "hikma.claim_gap_returns": {
        "ar": "في الأيام من {start} إلى {end}، بين آخر مطالبة مسجلة وبداية هذه الفترة، {count} مرتجع أو إلغاء فاتورة للمستشفى، ولن تدخل في أي مطالبة: اجعل بداية الفترة {first_day}، ثم اعرض المطالبة وسجّلها",
        "en": "{count} of the hospital's returns or voided invoices fall on {start} to {end}, between the last issued claim and the start of this period, and would be in no claim: start the period on {first_day}, then show the claim and record it",
    },
    "hikma.claim_gap_both": {
        "ar": "توجد {count} فاتورة و{returns} مرتجع للمستشفى في الأيام من {start} إلى {end}، بين آخر مطالبة مسجلة وبداية هذه الفترة، ولن تدخل في أي مطالبة: اجعل بداية الفترة {first_day}، ثم اعرض المطالبة وسجّلها",
        "en": "{count} of the hospital's invoices and {returns} returns fall on {start} to {end}, between the last issued claim and the start of this period, and would be in no claim: start the period on {first_day}, then show the claim and record it",
    },
    "hikma.advance_fixed": {
        "ar": "الدفعة المقدمة ثابتة 10,000 جنيه لكل فرع ولا تتغير من الإعدادات: المطالبة تخصمها من الفترة وتضيف دفعة الفترة التالية، وتغييرها يبعد الرقم المحسوب عن المتفق عليه",
        "en": "The advance is the agreed 10,000 EGP on every branch and is not changed from the settings: the claim takes it off the period and adds the next one, so another figure moves the net away from the agreed amount",
    },
    "hikma.claim_not_found": {
        "ar": "المطالبة المسجلة غير موجودة: أعد فتح الشاشة واختر الفترة مرة أخرى",
        "en": "The issued claim was not found: reopen the screen and choose the period again",
    },
    "sale.drawer_short": {
        "ar": "النقدية في الخزينة لا تكفي لإرجاع {owed} ج للعميل. حوّل المبلغ من الخزينة الرئيسية إلى الخزينة (الخزينة الرئيسية والحسابات ← تحويل بين الحسابات)، أو اطلبه من المدير، ثم ألغِ الفاتورة مرة أخرى.",
        "en": "The drawer does not hold enough cash to give {owed} EGP back to the customer. Move the amount from the main safe to the drawer (Main safe and accounts → Transfer between accounts), or ask the manager, then void the invoice again.",
    },
    "sale.drawer_short_balance": {
        "ar": "النقدية في الخزينة لا تكفي لإرجاع {owed} ج للعميل. حوّل المبلغ من الخزينة الرئيسية إلى الخزينة (الخزينة الرئيسية والحسابات ← تحويل بين الحسابات)، أو اطلبه من المدير، ثم ألغِ الفاتورة مرة أخرى. النقدية في الخزينة الآن {balance} ج.",
        "en": "The drawer does not hold enough cash to give {owed} EGP back to the customer. Move the amount from the main safe to the drawer (Main safe and accounts → Transfer between accounts), or ask the manager, then void the invoice again. The drawer now holds {balance} EGP.",
    },
    # ---- فواتير البيع (تقارير): الفترة والترقيم. كل نص يقول الشاشة والخطوة التالية
    "reports.datetime_invalid": {
        "ar": "التاريخ أو الساعة غير صحيحين: راجع التاريخ في شاشة فواتير البيع ثم أعد المحاولة",
        "en": "The date or time is not valid: check the date in the sales invoices screen, then try again",
    },
    "reports.page_invalid": {
        "ar": "رقم الصفحة غير صحيح: ابدأ من الصفحة الأولى في فواتير البيع ثم تنقّل من هناك",
        "en": "The page number is not valid: start from the first page in sales invoices, then page from there",
    },
    "reports.end_before_start": {
        "ar": "النهاية قبل البداية: بدّل التاريخين في فواتير البيع ثم أعد المحاولة",
        "en": "The end comes before the start: swap the two dates in sales invoices, then try again",
    },
    "reports.period_too_long": {
        "ar": "الفترة أطول من الحد المسموح (400 يوم): اختر فترة أقصر في فواتير البيع ثم أعد المحاولة",
        "en": "The period is longer than the limit (400 days): choose a shorter period in sales invoices, then try again",
    },
}

MESSAGES.update({
    "cash.no_open_shift": {
        "ar": "لا يوجد شيفت مفتوح: افتح الشيفت من شاشة «الشيفت» قبل أي عملية نقدية",
        "en": "No shift is open: open the shift from the Shift screen before any cash operation",
    },
    "cash.other_register_shift": {
        "ar": "هذا الشيفت يخص خزينة أخرى: افتح الشيفت من الخزينة التي تعمل عليها",
        "en": "This shift belongs to another drawer: open the shift from the drawer you are working on",
    },
    "cash.shift_required": {
        "ar": "حدّد الشيفت الذي تُغلقه: افتح شاشة «الشيفت» مرة أخرى، لأن الإغلاق دون رقم الشيفت قد يُغلق شيفتًا آخر",
        "en": "Name the shift you are closing: open the shift screen again, because a close without the shift's number "
              "can close another shift",
    },
    "cash.denoms_invalid": {
        "ar": "عدد الفئات غير صحيح: اكتب عددًا صحيحًا لا يكون بالسالب لكل فئة",
        "en": "The note counts are not valid: enter a whole number that is not negative for each note",
    },
    "cash.opening_invalid": {
        "ar": "رصيد بداية الشيفت غير صحيح: اكتب مبلغًا بالقرش لا يكون بالسالب",
        "en": "The opening balance is not valid: enter an amount in piastres that is not negative",
    },
    "cash.shift_already_open": {
        "ar": "يوجد شيفت مفتوح بالفعل على هذه الخزينة: أغلقه من شاشة «الشيفت» قبل فتح شيفت جديد",
        "en": "A shift is already open on this drawer: close it from the Shift screen before opening a new one",
    },
    "cash.shift_not_found": {
        "ar": "الشيفت غير موجود: حدّث شاشة «الشيفت» واختر الشيفت المفتوح",
        "en": "Shift not found: refresh the Shift screen and pick the open shift",
    },
    "cash.movement_reason_required": {
        "ar": "اكتب سبب الحركة",
        "en": "Enter the reason for the movement",
    },
    "cash.difference_note_required": {
        "ar": "يوجد فرق في الخزينة؛ اكتب سببه قبل الإغلاق",
        "en": "There is a difference in the drawer: enter its reason before closing",
    },
    "cash.movement_invalid": {
        "ar": "بيانات الحركة غير صحيحة: اكتب المبلغ والسبب ثم أعد التسجيل",
        "en": "The movement data is not valid: enter the amount and the reason, then record it again",
    },
    "cash.close_other_register": {
        "ar": "إغلاق شيفت خزينة أخرى للمالك أو المدير فقط: اطلب منه إغلاقه من شاشة «الشيفت»",
        "en": "Closing another drawer's shift is for the owner or the manager only: ask him to close it from the Shift screen",
    },
    "cash.shift_changed": {
        "ar": "أُغلق الشيفت أو تغيّر أثناء العدّ: حدّث الشاشة وعدّ الخزينة من جديد",
        "en": "The shift was closed or changed during the count: refresh the screen and count the drawer again",
    },
    "cash.amount_too_large": {
        "ar": "المبلغ أكبر من {limit} ج، وهو أكبر مما تحمله أي خزينة: راجع الرقم (قد يكون باركود قُرئ في خانة المبلغ) ثم اكتبه من جديد",
        "en": "The amount is more than {limit} EGP, more than any drawer holds: check the number (a barcode may have been read into the amount box) and enter it again",
    },
    "cash.counted_invalid": {
        "ar": "المبلغ المعدود غير صحيح: اكتب المبلغ بالقرش",
        "en": "The counted amount is not valid: enter the amount in piastres",
    },
    "cash.float_invalid": {
        "ar": "الفكة التي تبقى في الخزينة غير صحيحة: اكتبها بالقرش، صفرًا أو أكثر",
        "en": "The float kept in the drawer is not valid: enter an amount in piastres that is not negative",
    },
    "cash.float_too_large": {
        "ar": "الفكة التي تبقى في الخزينة أكبر من المبلغ المعدود: قلّل الفكة أو راجع العدّ",
        "en": "The float kept in the drawer is larger than the counted amount: reduce the float or check the count",
    },
    "cash.float_short_needs_reason": {
        "ar": "الفكة للشيفت الجاي ناقصة؛ اكتب سبب النقص قبل الإغلاق",
        "en": "The float for the next shift is short: write the reason for the shortfall before closing",
    },
    "cash.float_short_needs_ack": {
        "ar": "الفكة للشيفت الجاي ناقصة؛ أكّد إنك شفت النقص قبل الإغلاق",
        "en": "The float for the next shift is short: confirm you saw the shortfall before closing",
    },
    "cash.denoms_float_mismatch": {
        "ar": "الفئات المعدودة لا تكوّن الفكة التي تبقى في الخزينة: اختر مبلغًا من هذه الفئات، أو بدّل الفئات وعدّها مرة أخرى قبل الإغلاق",
        "en": "The counted notes do not make up the float kept in the drawer: pick an amount from these notes, or swap the notes and count them again before closing",
    },
    "cash.handover_required": {
        "ar": "سلّم النقدية إلى مدير أو المالك: اختر المستلم في شاشة «الشيفت»",
        "en": "Hand the cash to a manager or the owner: choose the receiver on the Shift screen",
    },
    "cash.handover_pin": {
        "ar": "الذي يستلم النقدية يكتب رقمه السري: اطلب منه إدخاله ثم أعد المحاولة",
        "en": "Whoever receives the cash types his PIN: ask him to enter it, then try again",
    },
    "cash.shift_report_owner": {
        "ar": "تقرير الشيفت للمدير والمالك فقط: اطلب منه طباعته",
        "en": "The shift report is for the manager and the owner only: ask him to print it",
    },
    # Owner 10/12/2026: «المفروض منقدرش نعمل تقفيل او فتح شيفت غير لما نعمل تشيك و استلام على فواتير التوصيل».
    # Three sentences, one per refusal: the close to a cashier who sees the drawer's figures, the same close to
    # one who may not (never the amount), and the open. Each names the real button and where it is.
    "cash.deliveries_unsettled": {
        "ar": "لا يمكن إغلاق الشيفت: ما زالت نقدية فواتير التوصيل ({count}) مع مندوب التوصيل ({amount} ج). استلم المبلغ منه أولًا: افتح «التوصيلات المفتوحة» من شاشة «الشيفت»، واضغط «وصل المبلغ إلى الخزينة» في كل فاتورة، ثم أغلق الشيفت",
        "en": "The shift cannot be closed: the cash of the delivery invoices ({count}) is still with the courier "
              "({amount} EGP). Take the money from him first: open 'Open deliveries' from the Shift screen, press "
              "'The money reached the drawer' on each invoice, then close the shift",
    },
    "cash.deliveries_unsettled_blind": {
        "ar": "لا يمكن إغلاق الشيفت: ما زالت نقدية فواتير التوصيل ({count}) مع مندوب التوصيل. استلم المبلغ منه أولًا: افتح «التوصيلات المفتوحة» من شاشة «الشيفت»، واضغط «وصل المبلغ إلى الخزينة» في كل فاتورة، ثم أغلق الشيفت",
        "en": "The shift cannot be closed: the cash of the delivery invoices ({count}) is still with the courier. "
              "Take the money from him first: open 'Open deliveries' from the Shift screen, press "
              "'The money reached the drawer' on each invoice, then close the shift",
    },
    "cash.deliveries_unchecked_open": {
        "ar": "لا يمكن فتح الشيفت: فواتير توصيل ({count}) خرجت ولم يُسجَّل تسليمها. افتح «التوصيلات المفتوحة» من شاشة البيع، وسجّل «تم التسليم» أو «العميل لغى الأوردر» في كل فاتورة، ثم افتح الشيفت",
        "en": "The shift cannot be opened: the delivery invoices ({count}) went out and their hand-over was never "
              "recorded. Open 'Open deliveries' from the Sale screen, record 'Delivered' or 'Customer cancelled "
              "the order' on each invoice, then open the shift",
    },
    "cash.deliveries_override_reason": {
        "ar": "اكتب سبب الإغلاق (٣ حروف على الأقل) قبل أن تغلق الشيفت وفيه فواتير توصيل لم تُستلم نقديتها، أو استلم المبلغ أولًا ثم أغلق",
        "en": "Write the reason for the close (at least 3 characters) before closing the shift with delivery "
              "invoices whose cash has not been received, or take the money first and then close",
    },
    "cash.deliveries_unchecked_open_reason": {
        "ar": "اكتب سبب فتح الشيفت (٣ حروف على الأقل) وفيه فواتير توصيل لم يُسجَّل تسليمها، أو سجّل «تم التسليم» في كل فاتورة ثم افتح الشيفت",
        "en": "Write the reason for the open (at least 3 characters) with delivery invoices whose hand-over was "
              "never recorded, or record 'Delivered' on each invoice and then open the shift",
    },
    "customer.phone_invalid": {
        "ar": "رقم الهاتف غير صحيح: {phone}. راجع الرقم واكتبه من جديد",
        "en": "Phone number is not valid: {phone}. Check the number and type it again",
    },
    "customer.phone_duplicate": {
        "ar": "الرقم مكتوب مرتين في الطلب: امسح أحد السطرين",
        "en": "The number is written twice in the request: remove one of the two lines",
    },
    "customer.sort_unknown": {
        "ar": "الترتيب غير معروف: اختر الترتيب من قائمة الترتيب في «العملاء»",
        "en": "Unknown sort order: choose the order from the sort list in Customers",
    },
        "customer.credit_limit_invalid": {
        "ar": "حد الآجل غير صحيح: اكتب مبلغًا بالقرش لا يكون بالسالب",
        "en": "Credit limit is not valid: enter an amount in piastres that is not negative",
    },
    "customer.contract_qty_invalid": {
        "ar": "الكمية أو المدة غير صحيحة: اكتب عددًا صحيحًا أكبر من صفر",
        "en": "Quantity or period is not valid: enter a whole number greater than zero",
    },
    "customer.customer_or_item_missing": {
        "ar": "العميل أو الصنف غير موجود: اختر العميل من «العملاء» والصنف من «الأصناف»",
        "en": "Customer or item not found: choose the customer in Customers and the item in Items",
    },
    "customer.whatsapp_opt_out": {
        "ar": "العميل لا يوافق على رسائل واتساب: فعّل الموافقة من صفحة العميل قبل الإرسال",
        "en": "The customer does not agree to WhatsApp messages: turn the consent on from his page before sending",
    },
    "customer.whatsapp_no_phone": {
        "ar": "لا يوجد رقم هاتف صالح لواتساب: اكتب رقم العميل في صفحته",
        "en": "No valid phone number for WhatsApp: enter the customer's number on his page",
    },
    "shift.denoms_invalid": {
        "ar": "الفئات غير صحيحة: اكتب عددًا صحيحًا لا يكون بالسالب لكل فئة",
        "en": "The note counts are not valid: enter a whole number that is not negative for each note",
    },
    "shift.amount_not_int": {
        "ar": "المبلغ يكون بالقرش (عددًا صحيحًا): اكتب المبلغ بالقرش",
        "en": "The amount must be in piastres (a whole number): enter the amount in piastres",
    },
    "shift.amount_negative": {
        "ar": "المبلغ لا يكون بالسالب: اكتب صفرًا أو مبلغًا أكبر",
        "en": "The amount cannot be negative: enter an amount from zero upwards",
    },
    "shift.denom_not_divisible": {
        "ar": "المبلغ لا يقبل القسمة على فئة {denom}: عدّل المبلغ أو اختر فئة أخرى",
        "en": "The amount does not divide by the {denom} note: change the amount or pick another note",
    },
    "change_count.big_note": {
        "ar": "عدّ الفكة لفئة 100 جنيه فأقل: لا تكتب فئة أكبر منها",
        "en": "The change count is for notes of 100 pounds and less: leave out anything bigger",
    },
    "change_count.empty": {
        "ar": "اكتب عدد كل فئة، واكتب 0 للفئة غير الموجودة",
        "en": "Write the number of every note, and 0 for a note that is not there",
    },
    "change_count.days_invalid": {
        "ar": "اختر كل كم يوم يُعدّ، من 0 (بدون تذكير) إلى {max}",
        "en": "Choose how many days between counts, from 0 (no reminder) to {max}",
    },
    "change_count.note_invalid": {
        "ar": "الملاحظة يجب أن تكون نصًا",
        "en": "The note must be text",
    },
    "shift.float_total_too_large": {
        "ar": "الفكة أكبر من 10,000 ج: راجع الأرقام",
        "en": "The float is more than 10,000 EGP: check the numbers",
    },
    "shift.not_found": {
        "ar": "الشيفت غير موجود: حدّث الشاشة واختر الشيفت المفتوح",
        "en": "Shift not found: refresh the screen and pick the open shift",
    },
    "rounding.mode_invalid": {
        "ar": "اختر تقريب الفاتورة: بلا تقريب، ربع جنيه، نصف جنيه، أو جنيه",
        "en": "Choose the invoice rounding: none, a quarter pound, half a pound, or a pound",
    },
    "rounding.limit_invalid": {
        "ar": "أقصى تقريب يدوي من صفر إلى 5 جنيه: اكتب المبلغ بالقرش داخل هذا المدى",
        "en": "The largest manual rounding is from zero to 5 EGP: enter the amount in piastres within that range",
    },
    "rounding.manual_invalid": {
        "ar": "التقريب اليدوي غير صحيح: اكتب مبلغًا بالقرش",
        "en": "Manual rounding is not valid: enter an amount in piastres",
    },
    "rounding.manual_off": {
        "ar": "التقريب اليدوي مغلق من الإعدادات: اطلب من المالك تفعيله من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات»",
        "en": "Manual rounding is switched off in the settings: ask the owner to turn it on in Program and backup → Printed invoice and labels",
    },
    "rounding.manual_over_limit": {
        "ar": "التقريب اليدوي أكبر من المسموح ({limit} ج): قلّل التقريب",
        "en": "Manual rounding is larger than allowed ({limit} EGP): reduce the rounding",
    },
    "rounding.cash_part_only": {
        "ar": "التقريب اليدوي على الجزء النقدي فقط: أزل التقريب أو أعطِ الباقي نقدًا",
        "en": "Manual rounding applies to the cash part only: remove the rounding, or give the change in cash",
    },
    "rounding.whole_only": {
        "ar": "التقريب اليدوي لأقرب جنيه تحت أو فوق فقط: اختر جنيهًا كاملًا",
        "en": "Manual rounding is to the nearest whole pound, down or up only: choose a whole pound",
    },
        "register.not_found": {
        "ar": "الخزينة غير موجودة: حدّث الشاشة واختر الخزينة من قائمة الخزائن",
        "en": "Drawer not found: refresh the screen and choose the drawer from the drawer list",
    },
    "register.no_branch": {
        "ar": "لا يوجد فرع متاح: اطلب من المالك إضافة فرع قبل إضافة خزينة",
        "en": "No branch available: ask the owner to add a branch before adding a drawer",
    },
    "register.name_required": {
        "ar": "اكتب اسم الخزينة",
        "en": "Enter the drawer name",
    },
    "register.owner_only": {
        "ar": "ربط الأجهزة وتعديل الأدراج للمالك أو المدير",
        "en": "Only an owner or manager can link devices and edit drawers",
    },
    "register.name_invalid": {
        "ar": "اسم الخزينة من حرف واحد إلى 80 حرفًا: اكتب اسمًا أقصر",
        "en": "The drawer name is from one to 80 characters: type a shorter name",
    },
    "register.choice_invalid": {
        "ar": "اختيار غير صحيح: اختر من الخيارات المعروضة",
        "en": "That choice is not valid: choose from the options shown",
    },
    "register.drawer_needs_printer": {
        "ar": "فتح الدرج يحتاج طابعة إيصالات مربوطة بهذه الخزينة: اربط الطابعة من «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج» قبل فتح الدرج",
        "en": "Opening the drawer needs a receipt printer linked to this drawer: link the printer in Program and backup → Receipt and drawer printer first",
    },
    "register.close_shift_first": {
        "ar": "أغلق شيفت الخزينة قبل إيقافها: افتح شاشة «الشيفت» وأغلق الشيفت",
        "en": "Close the drawer's shift before stopping it: open the Shift screen and close the shift",
    },
    "register.inactive": {
        "ar": "الخزينة متوقفة: اطلب من المالك تشغيلها قبل العمل عليها",
        "en": "The drawer is stopped: ask the owner to turn it on before working on it",
    },
})

MESSAGES.update({
    "sale.invoice_closed": {
        "ar": "الفاتورة مكتملة أو ملغاة، فلا يمكن التعديل ولا البيع فيها: افتح فاتورة جديدة",
        "en": "The invoice is completed or voided, so it cannot be edited or sold on: open a new invoice",
    },
    "sale.delivery_not_found": {
        "ar": "فاتورة التوصيل غير موجودة: افتح «التوصيلات المفتوحة» وحدّث القائمة",
        "en": "Delivery invoice not found: open Open deliveries and refresh the list",
    },
    "sale.line_not_in_invoice": {
        "ar": "السطر ليس في هذه الفاتورة: حدّث شاشة «مرتجع واستبدال» واختر الصنف من جديد",
        "en": "That line is not on this invoice: refresh the Return and exchange screen and pick the item again",
    },
    "money.amount_invalid": {
        "ar": "المبلغ غير صحيح: اكتب مبلغًا بالقرش أكبر من صفر",
        "en": "Amount is not valid: enter an amount in piastres greater than zero",
    },
    "money.account_not_found": {
        "ar": "الحساب غير موجود: اختر الحساب من «الخزينة الرئيسية والحسابات»",
        "en": "Account not found: choose the account in Main safe and accounts",
    },
    "money.account_inactive": {
        "ar": "الحساب موقوف: فعّله من «الخزينة الرئيسية والحسابات» قبل الحركة",
        "en": "The account is stopped: turn it on in Main safe and accounts before the movement",
    },
    "money.account_required": {
        "ar": "اختر الحساب الذي دُفع منه: الدفع من خارج حسابات البرنامج اختيار المالك وحده",
        "en": "Choose the account it was paid from: paying from outside the program's accounts is the owner's choice alone",
    },
    "money.account_negative": {
        "ar": "لا يمكن منع الرصيد السالب والحساب بالسالب: سوِّ الرصيد أولًا بتحويل أو إيداع من «الخزينة الرئيسية والحسابات»، ثم أعد المحاولة",
        "en": "The account balance is negative: bring it to zero first, then stop negatives",
    },
    "money.account_not_empty": {
        "ar": "الحساب فيه رصيد: حوّل الرصيد إلى حساب آخر أولًا",
        "en": "The account still holds a balance: move the balance to another account first",
    },
    "money.account_key_taken": {
        "ar": "الحساب {name} مربوط بمفتاح آخر: اختر مفتاحًا مختلفًا",
        "en": "The account {name} is already linked to another key: choose a different key",
    },
    "money.opening_exists": {
        "ar": "الرصيد الافتتاحي لهذا الحساب مسجل من قبل: أي فرق بعده يُسجل بالجرد",
        "en": "This account's opening balance is already recorded: any later difference is recorded by a stock count",
    },
    "money.balance_negative": {
        "ar": "الرصيد الصحيح لا يكون بالسالب في هذا الحساب: اكتب صفرًا أو أكثر",
        "en": "A corrected balance cannot be negative on this account: enter zero or more",
    },
    "money.owner_draw_only": {
        "ar": "الفلوس التي خارج الحسابات تُسجل بمسحوبات المالك أو إيداعه: اختر نوع الحركة",
        "en": "Money outside the accounts is recorded as the owner's drawings or deposit: choose the movement type",
    },
    "money.kind_invalid": {
        "ar": "نوع الحركة غير صحيح: اختر النوع من قائمة الحركات",
        "en": "Movement type is not valid: choose the type from the movement list",
    },
    "money.shift_open": {
        "ar": "الشيفت لم يُغلق بعد: أغلق الشيفت من شاشة «الشيفت» ثم أعد المحاولة",
        "en": "The shift is not closed yet: close it from the Shift screen, then try again",
    },
    "money.wallet_account_missing": {
        "ar": "حساب وسيلة الدفع الأصلية غير محدد في الفاتورة القديمة: اطلب من المالك تحديده من «الخزينة الرئيسية والحسابات»",
        "en": "The original payment method's account is not set on this old invoice: ask the owner to set it in Main safe and accounts",
    },
    "sales_split.period_invalid": {
        "ar": "فترة المبيعات غير صحيحة. اختر تاريخ بداية وتاريخ نهاية بالترتيب.",
        "en": "The sales period is invalid. Choose a start date and an end date in order.",
    },
    "sales_split.period_limit": {
        "ar": "اختر فترة مبيعات لا تزيد على 92 يومًا.",
        "en": "Choose a sales period of at most 92 days.",
    },
    "money.period_invalid": {
        "ar": "الفترة غير صحيحة: اختر تاريخ بداية قبل تاريخ النهاية",
        "en": "The period is not valid: choose a start date before the end date",
    },
    "contract.not_found": {
        "ar": "التعاقد غير موجود: افتح «العملاء» واختر التعاقد من تبويب التعاقدات",
        "en": "Contract not found: open Customers and choose the contract from the contracts tab",
    },
    "contract.name_taken": {
        "ar": "يوجد تعاقد بالاسم نفسه: اكتب اسمًا مختلفًا أو افتح التعاقد الموجود",
        "en": "A contract with that name exists: type a different name, or open the existing contract",
    },
    "contract.customer_not_found": {
        "ar": "العميل غير موجود: ابحث عنه في «العملاء» أو أضفه قبل التعاقد",
        "en": "Customer not found: find him in Customers or add him before the contract",
    },
    "contract.claim_invalid": {
        "ar": "بيانات المطالبة غير صحيحة: راجع المبلغ والتاريخ ثم أعد الحفظ",
        "en": "The claim data is not valid: check the amount and the date, then save again",
    },
    "contract.needs_contract_customer": {
        "ar": "المطالبة لفواتير التعاقد فقط: اختر عميلًا على تعاقد أولًا",
        "en": "A claim covers contract invoices only: choose a customer on a contract first",
    },
    "attach.empty_file": {
        "ar": "الملف فارغ: اختر صورة أخرى",
        "en": "The file is empty: choose another photo",
    },
    "attach.too_big": {
        "ar": "الصورة أكبر من 8 ميجا: صوّرها بدقة أقل أو اضغطها قبل الرفع",
        "en": "The photo is larger than 8 MB: take it at a lower quality or compress it before uploading",
    },
    "attach.already_attached": {
        "ar": "هذه الصورة مسجلة مع هذه الفاتورة من قبل: اختر صورة أخرى",
        "en": "This photo is already attached to this invoice: choose another one",
    },
    "attach.not_found": {
        "ar": "المرفق غير موجود: حدّث شاشة الفاتورة واختر المرفق من جديد",
        "en": "Attachment not found: refresh the invoice screen and pick the attachment again",
    },
    "attach.file_missing": {
        "ar": "ملف الصورة غير موجود على هذا الجهاز: ارفع الصورة مرة أخرى",
        "en": "The photo file is not on this device: upload the photo again",
    },
})

MESSAGES.update({
    "estock.no_history": {
        "ar": "لا يوجد تاريخ إي ستوك: استورد ملف إي ستوك من شاشة الاستيراد على جهاز إي ستوك",
        "en": "There is no eStock history: import the eStock file from the import screen on the eStock computer",
    },
    "estock.dup_invoice": {
        "ar": "فاتورة إي ستوك هذه مسجلة أكثر من مرة ببيانات مختلفة: المرتجع عليها موقوف إلى أن يراجعها المالك",
        "en": "This eStock invoice is recorded more than once with different data: returns on it are on hold until the owner reviews it",
    },
    "estock.impossible_line": {
        "ar": "فاتورة إي ستوك هذه (أو مرتجعها) بها سطر عُزل في النقل بقيم مستحيلة: المرتجع عليها موقوف إلى أن يراجعها المالك",
        "en": "This eStock invoice (or its return) has a line isolated in the transfer with impossible values: returns on it are on hold until the owner reviews it",
    },
    "estock.loose_return": {
        "ar": "في تاريخ إي ستوك مرتجع رقم فاتورته غير مقروء، وقد يكون من هذه الفاتورة: المرتجع عليها موقوف إلى أن يراجعها المالك حتى لا تُرد القيمة مرتين",
        "en": "The eStock history has a return whose invoice number cannot be read, and it may be of this invoice: returns on it are on hold until the owner reviews it, so that nothing is refunded twice",
    },
    "estock.not_in_history": {
        "ar": "هذه الفاتورة ليست في تاريخ إي ستوك: راجع رقم الفاتورة أو حدّث ملف إي ستوك",
        "en": "This invoice is not in the eStock history: check the invoice number or refresh the eStock file",
    },
    "estock.dup_twice": {
        "ar": "فاتورة إي ستوك هذه مسجلة مرتين ببيانات مختلفة: المرتجع عليها موقوف إلى أن يراجعها المالك",
        "en": "This eStock invoice is recorded twice with different data: returns on it are on hold until the owner reviews it",
    },
    "estock.dup_line": {
        "ar": "فاتورة إي ستوك هذه بها سطران بالرقم نفسه وبيانات مختلفة: المرتجع عليها موقوف إلى أن يراجعها المالك",
        "en": "This eStock invoice has two lines with the same number and different data: returns on it are on hold until the owner reviews it",
    },
    "estock.key_required": {
        "ar": "مفتاح العملية مطلوب: أعد تحميل شاشة «مرتجع واستبدال» ثم أعد المحاولة",
        "en": "An operation key is required: reload the Return and exchange screen and try again",
    },
    "estock.duplicate_line": {
        "ar": "السطر مكرر في المرتجع: امسح السطر المكرر",
        "en": "The line is repeated in the return: remove the repeated line",
    },
    "estock.line_missing": {
        "ar": "هذا السطر ليس في الفاتورة: حدّث الشاشة واختر السطر من جديد",
        "en": "That line is not on the invoice: refresh the screen and pick the line again",
    },
    "estock.item_unmapped": {
        "ar": "صنف الفاتورة القديمة غير مربوط بصنف في البرنامج: اطلب من المالك ربطه من «الأصناف»",
        "en": "The old invoice's item is not linked to an item in the program: ask the owner to link it in Items",
    },
    "estock.fractional_line": {
        "ar": "كمية السطر في إي ستوك ليست عددًا صحيحًا من الوحدات: راجع الوحدة قبل المرتجع",
        "en": "The line quantity in eStock is not a whole number of units: check the unit before the return",
    },
    "estock.return_exceeds_sold": {
        "ar": "الباقي من هذا السطر {qty} وحدة فقط: قلّل الكمية",
        "en": "Only {qty} units are left on this line: reduce the quantity",
    },
    "estock.refund_exceeds_received": {
        "ar": "المرتجع أكبر من المبلغ المدفوع في هذه الفاتورة: قلّل المبلغ المرتجع",
        "en": "The return is larger than the amount paid on this invoice: reduce the refunded amount",
    },
    "estock.customer_missing": {
        "ar": "عميل الفاتورة غير موجود: ابحث عنه في «العملاء» أو أضفه",
        "en": "The invoice's customer is not found: find him in Customers or add him",
    },
    "print.labels_in_browser": {
        "ar": "طابعة الملصقات مضبوطة على الطباعة من المتصفح: اطبع الملصق من نافذة المتصفح أو غيّر الطابعة من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات ← طابعة الملصقات»",
        "en": "The label printer is set to print from the browser: print the label from the browser window, or change the printer in Program and backup → Printed invoice and labels → Label printer",
    },
    "print.label_printer_invalid": {
        "ar": "نوع طابعة الملصقات غير صحيح: اختر الطابعة من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات ← طابعة الملصقات»",
        "en": "Label printer type is not valid: choose the printer in Program and backup → Printed invoice and labels → Label printer",
    },
    "print.label_barcode": {
        "ar": "لا يمكن طباعة ملصق «{name}»: {why}. أضف باركودًا للصنف، أو غيّر الكود إلى حروف إنجليزية وأرقام، أو اطبع الملصق بدون باركود من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات».",
        "en": "The label for «{name}» cannot be printed: {why}. Add a barcode to the item, change the code to English letters and digits, or print the label without a barcode from Program → Printed invoice and labels.",
    },
    "print.label_code_not_english": {
        "ar": "الكود «{code}» به حروف غير إنجليزية، والباركود يُطبع بحروف إنجليزية وأرقام فقط",
        "en": "the code «{code}» has non-English letters, and a barcode prints English letters and digits only",
    },
    "print.label_no_code": {
        "ar": "الصنف بلا باركود وبلا كود يمكن طباعته",
        "en": "the item has neither a barcode nor a code that can be printed",
    },
})

MESSAGES.update({
    "api.limit_invalid": {
        "ar": "قيمة limit غير صحيحة: اكتب عددًا صحيحًا أكبر من صفر",
        "en": "The limit value is not valid: enter a whole number greater than zero",
    },
    "api.length_unknown": {
        "ar": "حجم الطلب غير معروف: أعد إرسال الطلب من الشاشة",
        "en": "The request size is unknown: send the request again from the screen",
    },
    "api.number_too_big": {
        "ar": "رقم أكبر من المسموح في الطلب: راجع الأرقام وأعد المحاولة",
        "en": "A number in the request is too big: check the figures and try again",
    },
    "api.address_unreadable": {
        "ar": "التاريخ أو الرقم في عنوان الصفحة غير مقبول: اختر الفترة من الشاشة وأعد المحاولة",
        "en": "The date or the number in the address is not accepted: choose the period on the screen and try again",
    },
    "api.body_invalid": {
        "ar": "صيغة الطلب غير صحيحة: حدّث الشاشة وأعد المحاولة",
        "en": "The request format is not valid: refresh the screen and try again",
    },
    "api.file_too_big": {
        "ar": "حجم الملف أكبر من المسموح: اختر ملفًا أصغر أو اضغط الصورة قبل الرفع",
        "en": "The file is larger than allowed: choose a smaller file or compress the photo before uploading",
    },
    "api.request_too_large": {
        "ar": "الطلب كبير جدًا: قلّل حجم الملفات المرسلة في المرة الواحدة",
        "en": "The request is too large: send fewer or smaller files at a time",
    },
    "api.idempotency_mismatch": {
        "ar": "نفس الطلب أُرسل مرتين ببيانات مختلفة: أعد تحميل الشاشة وابدأ العملية من جديد",
        "en": "The same request key was used for a different request: reload the screen and start the operation again",
    },
    "api.perms_changed": {
        "ar": "تغيّرت صلاحياتك بعد هذه العملية: راجع نتيجتها من شاشتها قبل أن تعيدها",
        "en": "Your permissions changed after this operation: check its result on its screen before repeating it",
    },
    "api.approval_intent_required": {
        "ar": "هذه العملية تحتاج موافقة: افتح العملية نفسها من شاشتها، ثم اطلب من المالك أو المدير الموافقة عليها",
        "en": "This operation needs approval: open it from its screen, then request approval with the approval button",
    },
    "api.rounding_mode_required": {
        "ar": "اختر تقريب الفاتورة من شاشة البيع قبل الحفظ",
        "en": "Choose the invoice rounding on the sale screen before saving",
    },
    "api.refund_order_invalid": {
        "ar": "اختر ترتيبًا يذكر كل وسيلة رد مرة واحدة: راجع ترتيب وسائل الرد",
        "en": "Choose an order that lists every refund method once: check the order of refund methods",
    },
    "api.return_rule_invalid": {
        "ar": "اختر تشغيلًا أو إيقافًا لقاعدة المرتجع",
        "en": "Choose on or off for the return rule",
    },
    "api.customer_paid_invalid": {
        "ar": "المبلغ المدفوع من العميل غير صحيح: اكتب مبلغًا بالقرش لا يكون بالسالب",
        "en": "The amount the customer paid is not valid: enter an amount in piastres that is not negative",
    },
    "api.device_result_missing": {
        "ar": "نتيجة أجهزة الفاتورة غير متاحة: أعد إرسال الفاتورة إلى الجهاز من شاشة البيع",
        "en": "The invoice device result is not available: send the invoice to the device again from the sale screen",
    },
    "api.shift_invalid": {
        "ar": "بيانات الشيفت غير صحيحة: حدّث شاشة «الشيفت» ثم أعد المحاولة",
        "en": "The shift data is not valid: refresh the Shift screen, then try again",
    },
    "api.balance_invalid": {
        "ar": "اكتب الرصيد الصحيح بالقرش",
        "en": "Enter the correct balance in piastres",
    },
    "approval.intent_required": {
        "ar": "اطلب الموافقة من العملية نفسها: افتح العملية ثم اضغط زر الموافقة",
        "en": "Request the approval from the operation itself: open the operation, then press the approval button",
    },
    "approval.wrong_intent": {
        "ar": "الموافقة المطلوبة لعملية أخرى: افتح العملية التي تحتاج الموافقة وأعد الطلب",
        "en": "That approval belongs to another operation: open the operation that needs approval and request it again",
    },
    "approval.changed_since": {
        "ar": "تغيّرت الفاتورة بعد ظهور طلب الموافقة: اطلبها من جديد على ما في الفاتورة الآن",
        "en": "The invoice changed after the approval was asked for: ask for it again on what the invoice holds now",
    },
    "approval.mismatch": {
        "ar": "الموافقة لعملية مختلفة: أعد طلب الموافقة من العملية نفسها",
        "en": "The approval is for a different operation: request it again from the operation itself",
    },
    "approval.approver_invalid": {
        "ar": "صلاحية الموافق تغيّرت: أعد طلب الموافقة من العملية نفسها",
        "en": "The approver's permission changed: request the approval again from the operation itself",
    },
    "approval.box_closed": {
        "ar": "الموافقة بالرقم السري متوقفة لهذا الشخص بعد محاولات خاطئة كثيرة: يسجّل الدخول بكلمة المرور على أي جهاز لتعود، أو اختر شخصًا آخر يوافق",
        "en": "Approval by PIN is stopped for this person after too many wrong tries: he signs in with his password on any device to bring it back, or choose someone else to approve",
    },
    "approval.closed_title": {
        "ar": "توقفت الموافقة بالرقم السري بعد {n} محاولة خاطئة في يوم واحد",
        "en": "Approval by PIN stopped after {n} wrong tries in one day",
    },
    "approval.closed_body": {
        "ar": "{name}: تعود الموافقة عندما يسجّل الدخول بكلمة المرور من جديد، والأفضل أن يغيّر رقمه السري",
        "en": "{name}: approval comes back when he signs in with his password again, and it is better that he changes his PIN",
    },
    # what an approval opens, line by line (core/approval_words.py)
    "approval.open_colleague": {"ar": "فتح فاتورة باعها شخص آخر", "en": "Open an invoice someone else sold"},
    "approval.fact_invoice": {"ar": "رقم الفاتورة", "en": "Invoice"},
    "approval.fact_old_invoice": {"ar": "رقمها في البرنامج القديم", "en": "Its number in the old program"},
    "approval.fact_seller": {"ar": "البائع", "en": "Sold by"},
    "approval.fact_sold_at": {"ar": "وقت البيع", "en": "Sold at"},
    "approval.fact_late": {"ar": "مدة المرتجع", "en": "Return period"},
    "approval.late": {"ar": "مرّ {age} يومًا، والمدة {days}", "en": "{age} days have passed, the period is {days}"},
    "approval.fact_goods": {"ar": "يرجع للمخزون", "en": "Back to stock"},
    "approval.fact_more": {"ar": "وأصناف أخرى", "en": "And more items"},
    "approval.fact_new_total": {"ar": "فاتورة الاستبدال", "en": "Replacement invoice"},
    "approval.fact_refund": {"ar": "يُرد للعميل", "en": "Refund to the customer"},
    "approval.fact_reason": {"ar": "السبب", "en": "Reason"},
    "approval.fact_customer": {"ar": "العميل", "en": "Customer"},
    "approval.fact_total": {"ar": "إجمالي الفاتورة", "en": "Invoice total"},
    "approval.fact_credit": {"ar": "آجل على حسابه", "en": "On his account"},
    "approval.fact_owes_now": {"ar": "عليه الآن", "en": "He owes now"},
    "approval.fact_owes_after": {"ar": "عليه بعدها", "en": "He will owe"},
    "approval.fact_limit": {"ar": "حد الآجل", "en": "Credit limit"},
    "approval.fact_warning": {"ar": "التنبيه", "en": "Warning"},
    "approval.fact_item": {"ar": "الصنف", "en": "Item"},
    "approval.fact_before": {"ar": "القيمة قبل الخصم", "en": "Value before the discount"},
    "approval.fact_amount": {"ar": "المبلغ", "en": "Amount"},
    "approval.fact_from": {"ar": "يسلّمه", "en": "Handed over by"},
    "approval.fact_supplier": {"ar": "المورد", "en": "Supplier"},
    "approval.fact_count": {"ar": "عدد الأصناف", "en": "Number of items"},
    "approval.fact_price_now": {"ar": "السعر الآن", "en": "Price now"},
    "approval.fact_price_new": {"ar": "السعر الجديد", "en": "New price"},
    "approval.fact_price_listed": {"ar": "السعر المسجل", "en": "Registered price"},
    "approval.fact_price_here": {"ar": "السعر في هذه الفاتورة", "en": "Price in this invoice"},
    "approval.fact_lot": {"ar": "الصلاحية المختارة", "en": "Chosen expiry"},
    "approval.fact_lot_nearest": {"ar": "الأقرب صلاحية", "en": "Nearest expiry"},
    "approval.fact_change": {"ar": "تغيير الرصيد", "en": "Stock change"},
    "approval.stock_becomes": {"ar": "يصبح {qty}", "en": "becomes {qty}"},
    "approval.fact_paid_out": {"ar": "يخرج من الخزينة", "en": "Paid out of the drawer"},
    "approval.fact_paid_in": {"ar": "يدخل الخزينة", "en": "Put into the drawer"},
    "approval.not_said": {"ar": "غير مكتوب في الطلب", "en": "not written in the request"},
    "approval.fact_cut": {"ar": "خصم من المورد", "en": "Supplier's discount"},
    "approval.fact_from_place": {"ar": "من", "en": "From"},
    "approval.fact_to_place": {"ar": "إلى", "en": "To"},
    "approval.fact_place": {"ar": "الحساب", "en": "Account"},
    "approval.fact_balance": {"ar": "الرصيد يصبح", "en": "Balance becomes"},
    "approval.fact_goods_out": {"ar": "يخرج من المخزون", "en": "Out of stock"},
    "approval.fact_expiry_now": {"ar": "الصلاحية الآن", "en": "Expiry now"},
    "approval.fact_expiry_new": {"ar": "الصلاحية الجديدة", "en": "New expiry"},
    "approval.fact_limit_new": {"ar": "حد الآجل الجديد", "en": "New credit limit"},
    "catalog.possible_duplicate": {
        "ar": "يوجد صنف مشابه جدًا: راجع «الأصناف» قبل الإضافة، أو أكمل إن كان صنفًا مختلفًا",
        "en": "A very similar item exists: check the item list before adding",
    },
    "catalog.duplicate_needs_approval": {
        "ar": "الصنف يشبه صنفًا مسجلًا: {names}. إضافته مرة أخرى تحتاج موافقة المالك أو المدير",
        "en": "The item looks like a recorded one: {names}. Adding it again needs the owner's or the manager's approval",
    },
    "catalog.item_not_found": {
        "ar": "الصنف غير موجود: ابحث عنه في «الأصناف» أو أضفه",
        "en": "Item not found: search for it in Items, or add it",
    },
    "catalog.has_stock": {
        "ar": "الصنف له حركات مخزون فلا يتحول إلى خدمة: أضف صنف خدمة جديدًا",
        "en": "The item has stock movements and cannot become a service: add a new service item",
    },
    "catalog.merged_item": {
        "ar": "هذا الصنف مدموج في صنف آخر. أرجع الدمج من بطاقة الصنف الذي بقي",
        "en": "This item was merged into another one. Undo the merge from the card that stayed",
    },
    "catalog.barcode_invalid": {
        "ar": "باركود غير صحيح: اكتب باركودًا من أرقام أو حروف إنجليزية",
        "en": "Barcode is not valid: type a barcode of digits or English letters",
    },
    "catalog.barcode_taken": {
        "ar": "الباركود مسجل على صنف آخر: افتح ذلك الصنف أو اكتب باركودًا مختلفًا",
        "en": "That barcode belongs to another item: open that item, or type a different barcode",
    },
    "inventory.service_no_stock": {
        "ar": "«{name}» خدمة وليس لها مخزون، فلا يُسجَّل لها رصيد. إذا كانت لها عبوات على الرف، ألغِ علامة «خدمة» من بطاقتها أولًا",
        "en": "“{name}” is a service and has no stock, so no balance is recorded for it. If it has packs on the shelf, take the Service mark off its card first",
    },
    "inventory.item_not_found": {
        "ar": "الصنف غير موجود: ابحث عنه بالباركود أو الاسم في «الأصناف»",
        "en": "Item not found: search for it by barcode or name in Items",
    },
    "inventory.stock_gone": {
        "ar": "الكمية غير متاحة في المخزون (ربما بيعت): حدّث الشاشة وقلّل الكمية",
        "en": "That quantity is not available in stock (it may have sold): refresh and reduce the quantity",
    },
})


_DAY, _DAY_READ = re.compile(r"(\d{4})-(\d{2})-(\d{2})\Z"), re.compile(r"(\d{2})/(\d{2})/(\d{4})\Z")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day_read(value):
    """A stored day the way he reads it, the day first (owner 05/12): 2026-02-01 -> 01/02/2026. Anything else as it is."""
    m = _DAY.match(value) if isinstance(value, str) else None
    return f"{m[3]}/{m[2]}/{m[1]}" if m else value


def month_read(iso: str) -> str:
    """The same for a stored month: 2026-12 -> 12/2026."""
    return f"{iso[5:7]}/{iso[:4]}"


def moment_read(iso: str) -> str:
    """The same for a stored local moment, with its time: 2026-02-01T13:20:05 -> 01/02/2026 13:20."""
    return f"{day_read(iso[:10])} {iso[11:16]}"


def _day_english(value):
    """01 Feb 2026 for an English reader, as on the screens: he takes 01/02 for the second of January."""
    m = _DAY_READ.match(day_read(value)) if isinstance(value, str) else None
    return f"{m[1]} {_MONTHS[int(m[2]) - 1]} {m[3]}" if m and 1 <= int(m[2]) <= 12 else value


def msg(key: str, **values) -> str:
    """The Arabic text of `key`, with `{name}` placeholders filled from `values`; a stored day is written day first.

    An unknown key returns the key itself: a typo shows up as `sale.some_key` on the screen instead of
    turning a refusal into a crash, so no refusal ever changes behaviour because of this module.
    """
    entry = MESSAGES.get(key)
    if entry is None:
        return key
    text = entry["ar"]
    return text.format(**{name: day_read(value) for name, value in values.items()}) if values else text


_LIST_LABELS = ("sale.method_card", "sale.method_transfer", "sale.method_cash", "sale.method_credit",
                 "sale.method_card_pending", "sale.method_transfer_pending", "sale.method_cash_pending",
                 "sale.method_credit_pending")


def translate(text) -> str | None:
    """The English of a text this module produced, or None when it did not produce it.

    The screen sends its language with each request, so a refusal is served in English to a cashier
    reading English: an exact match first, then the entry whose Arabic matches with its {values} filled.
    A value that is itself one of this module's texts is translated too, so a sentence does not carry
    half Arabic into the English screen (the delivery path inside {steps} is the case that found this).
    """
    if not isinstance(text, str):
        return None
    separator = MESSAGES["sale.list_separator"]
    try:
        for entry in MESSAGES.values():
            if entry["ar"] == text:
                return entry["en"]
        # A list built at run time (the refund limit's four methods) is several of this module's own texts
        # joined by the list separator: each piece translates on its own, so an English screen does not get
        # half an Arabic sentence. Tried before the templates, or a lazy {amount} would swallow the list.
        parts = text.split(separator["ar"])
        labels = [MESSAGES[key]["ar"].split("{")[0] for key in _LIST_LABELS]
        if len(parts) > 1 and all(any(p.startswith(label) for label in labels) for p in parts):
            pieces = [translate(piece) for piece in parts]
            if all(pieces):
                return separator["en"].join(pieces)
        for pattern, english in _templates():
            match = pattern.match(text)
            if match:
                values = {name: (translate(value) or _day_english(value)) for name, value in match.groupdict().items()}
                return english.format(**values)
    except Exception:            # a translation must never take down a refusal
        return None
    return None


_TEMPLATES: list | None = None


def _templates() -> list:
    global _TEMPLATES
    if _TEMPLATES is None:
        _TEMPLATES = []
        for entry in MESSAGES.values():
            parts, names = [], []
            for literal, name, spec, conv in string.Formatter().parse(entry["ar"]):
                parts.append(re.escape(literal))
                if name is not None:
                    parts.append(f"(?P<{name}>.+?)")
                    names.append(name)
            _TEMPLATES.append((re.compile("".join(parts) + r"\Z", re.S), entry["en"]))
    return _TEMPLATES


def msg_en(key: str, **values) -> str:
    """The English text of `key`, the second half of every entry (used by the English screens)."""
    entry = MESSAGES.get(key)
    if entry is None:
        return key
    text = entry["en"]
    return text.format(**{name: _day_english(value) for name, value in values.items()}) if values else text

MESSAGES.update({
    "sale.stock_available": {
        "ar": "الكمية المتاحة للبيع {qty}: قلّل الكمية المطلوبة",
        "en": "The quantity available to sell is {qty}: reduce the quantity asked for",
    },
    "sale.stock_expired": {
        "ar": " (يوجد {qty} منتهية الصلاحية لا تُباع)",
        "en": " ({qty} are expired and not for sale)",
    },
    "sale.stock_recalled": {
        "ar": " (يوجد {qty} من تشغيلة عليها منشور سحب مؤكد لا تُباع)",
        "en": " ({qty} are from a batch under a confirmed recall and are not for sale)",
    },
    "sale.below_cost_label": {
        "ar": "خصم تحت التكلفة على {name}",
        "en": "Discount below cost on {name}",
    },
    "money.discount_above_owed": {
        "ar": "الخصم ({discount} ج) أكبر من المستحق على الحساب ({owed} ج): راجع الرصيد المكتوب وإشارته. وما زاد على المستحق يُسجَّل مع الفاتورة التالية",
        "en": "The discount ({discount} EGP) is larger than what is owed on the account ({owed} EGP): check the balance typed and its sign. What is above it is recorded with the next invoice",
    },
    "money.drawer_empty": {
        "ar": "النقدية في الخزينة لا تكفي للصرف: سجّل إيداعًا في الخزينة من «الشيفت» قبل الصرف",
        "en": "The drawer does not hold enough cash for this payout: record a deposit into the drawer from the Shift screen first",
    },
    "money.drawer_empty_max": {
        "ar": "النقدية في الخزينة لا تكفي للصرف: الحد الأقصى المتاح {amount} ج. سجّل إيداعًا في الخزينة من «الشيفت» ثم أعد المحاولة",
        "en": "The drawer does not hold enough cash for this payout: at most {amount} EGP is available. Record a deposit into the drawer from the Shift screen, then try again",
    },
})

MESSAGES.update({
    "api.estock_local_only": {
        "ar": "نقل إي ستوك يُفتح من الكمبيوتر الذي عليه إي ستوك: افتح البرنامج على ذلك الجهاز ثم أعد المحاولة",
        "en": "The eStock transfer opens on the computer that has eStock: open the program on that machine and try again",
    },
    "api.import_running": {
        "ar": "يوجد ملف قيد التحليل: انتظر حتى ينتهي ثم أعد المحاولة",
        "en": "A file is still being analysed: wait for it to finish, then try again",
    },
    "print.drawer_kick_disabled": {
        "ar": "فتح الدرج متوقف على هذا الجهاز: يفعّله المالك أو المدير من «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج»",
        "en": "Opening the drawer is switched off on this machine: turn it on in the drawer settings",
    },
    "backup.no_space": {
        "ar": "لا توجد مساحة كافية لملف النسخة الاحتياطية: {detail}. أفرغ مساحة على القرص ثم أعد المحاولة",
        "en": "There is not enough space for the backup file: {detail}. Free space on the disk, then try again",
    },
    "backup.restore_local_only": {
        "ar": "الاسترجاع يتم من جهاز الصيدلية نفسه فقط",
        "en": "A restore runs on the pharmacy's own PC only",
    },
    "backup.cloud_folder": {
        "ar": "هذا مجلد بيتزامن مع النت (ون درايف، دروب بوكس، جوجل درايف، آي كلاود، ميجا، pCloud، نكست كلاود، بوكس، سينك ثينج)؛ اختر ذاكرة فلاش أو مجلدًا على الجهاز نفسه",
        "en": "This folder syncs to the internet (OneDrive, Dropbox, Google Drive, iCloud Drive, Mega, pCloud, Nextcloud, Box, Syncthing); choose a flash drive or a folder on this PC",
    },
    "report.deadstock_days_invalid": {
        "ar": "المدة لازم تكون 30 أو 60 أو 90 أو 180 أو 365 يوم",
        "en": "The period must be 30, 60, 90, 180 or 365 days",
    },
    "auth.pin_session_limited": {
        "ar": "هذه الخطوة تحتاج الدخول بكلمة المرور، وليس بالرقم السري",
        "en": "This step needs a sign-in with your password, not the PIN",
    },
    "auth.password_only": {
        "ar": "ليس لديك صلاحية: {label}. لا يفتحها الرقم السري: سجّل الدخول بكلمة المرور من حساب له هذه الصلاحية",
        "en": "You do not have this permission: {label}. A PIN does not open it: sign in with the password of an account that has it",
    },
    "data_home.local_only": {
        "ar": "تسجيل جهاز بيانات الصيدلية يتم من شاشة الجهاز نفسه فقط",
        "en": "The pharmacy's data PC is recorded from that PC's own screen only",
    },
    "data_home.owner_only": {
        "ar": "تسجيل جهاز بيانات الصيدلية للمالك فقط",
        "en": "Only the owner records the pharmacy's data PC",
    },
    "data_home.wrong_password": {
        "ar": "كلمة المرور غير صحيحة، ولم يُسجَّل شيء",
        "en": "The password is not correct; nothing was recorded",
    },
    "data_home.pin_session": {
        "ar": "سجّل الدخول بكلمة المرور أولًا، وليس بالرقم السري",
        "en": "Sign in with your password first, not with the PIN",
    },
    "data_home.no_name": {
        "ar": "تعذّرت قراءة اسم هذا الجهاز من ويندوز، ولم يُسجَّل شيء",
        "en": "This PC's name could not be read from Windows; nothing was recorded",
    },
    "backup.flash_dir_local_only": {
        "ar": "مكان نسخة الفلاشة بيتغير من جهاز الصيدلية نفسه فقط",
        "en": "The flash drive folder is changed on the pharmacy's own PC only",
    },
    "backup.local_dir_local_only": {
        "ar": "مكان النسخ بيتغير من جهاز الصيدلية نفسه فقط",
        "en": "The backups place is changed on the pharmacy's own PC only",
    },
    "backup.choose_file": {
        "ar": "اختر ملف النسخة الاحتياطية",
        "en": "Choose the backup file",
    },
    "backup.file_too_large": {
        "ar": "ملف النسخة الاحتياطية أكبر من 4 جيجا",
        "en": "The backup file is larger than 4 GB",
    },
    "backup.restore_install_only": {
        "ar": "الاسترجاع من هنا يعمل في النسخة المثبتة فقط. استخدم الأمر restore",
        "en": "Restoring from here works in the installed copy only. Use the restore command",
    },
    "backup.confirm_word": {
        "ar": "اكتب كلمة التأكيد كما هي مكتوبة على الشاشة؛ لم يتغير شيء",
        "en": "Type the confirmation word exactly as it is written on the screen; nothing was changed",
    },
    "backup.inspect_again": {
        "ar": "افحص ملف النسخة مرة أخرى قبل الاسترجاع",
        "en": "Inspect the backup file again before restoring",
    },
    "backup.file_unsound": {
        "ar": "ملف النسخة الاحتياطية غير سليم: {detail}",
        "en": "The backup file is not sound: {detail}",
    },
    "backup.confirm_not_saved": {
        "ar": "لم نتمكن من حفظ تأكيدك على القرص؛ لم يتغير شيء. حاول مرة أخرى",
        "en": "Your confirmation could not be saved to disk; nothing was changed. Try again",
    },
    "backup.stage_failed": {
        "ar": "تعذّر تجهيز ملف الاسترجاع: {detail}",
        "en": "The restore file could not be prepared: {detail}",
    },
    "backup.bad_action": {
        "ar": "أمر غير معروف",
        "en": "Unknown action",
    },
    "backup.restore_warnings": {
        "ar": "هذه النسخة بها فرق رصيد في المخزون أو سجل مراجعة مكسور. الملف نفسه سليم والبيانات مقروءة، وستُرجع كما هي. راجع التحذيرات ثم أكّد الموافقة",
        "en": "This backup has a stock balance difference or a broken audit log. The file itself is sound and the data readable, and it will be restored as it is. Check the warnings, then confirm",
    },
})

MESSAGES.update({
    "catalog.invalid_data": {
        "ar": "بيانات الصنف غير صحيحة: راجع الاسم والتركيز والعبوة والسعر ثم أعد الحفظ. التفصيل في سجل البرنامج",
        "en": "The item data is not valid: check the name, strength, pack and price, then save again. The detail is in the program log",
    },
})

# The «خطأ» refusals the audit found still typed in the code, not owned by this file (batch one of the 87).
MESSAGES.update({
    "print.failed": {
        "ar": "تعذرت الطباعة: راجع الطابعة (التشغيل، الورق، الاتصال) ثم أعد المحاولة",
        "en": "Printing failed: check the printer (power, paper, connection), then try again",
    },
    "print.label_size_invalid": {
        "ar": "مقاس الملصق غير صحيح: اختر مقاسًا بين 20 و110 مم عرضًا وبين 10 و80 مم ارتفاعًا",
        "en": "The label size is not valid: width 20 to 110 mm and height 10 to 80 mm",
    },
    "print.label_too_small": {
        "ar": "الملصق أصغر من أن يحمل الحقول المختارة: أوقف بعض الحقول، أو اختر مقاسًا أعرض أو أكبر",
        "en": "The label is too small for the chosen fields: switch some fields off, or choose a wider or larger size",
    },
    # جزء ج، 22/12: a code too wide for the label had this same sentence, so the answer to «my code is long»
    # was «switch some fields off», which cannot make a code narrower. The width refusal names the width it
    # needs and the control that changes it: the size on a roll, the column count on an A4 sheet.
    "print.label_code_too_wide": {
        "ar": "الكود أطول من عرض الملصق: يحتاج {need} مم والملصق الحالي يعطي {have} مم. اختر مقاسًا أعرض يصل إلى {widest} مم",
        "en": "The code is wider than the label: it needs {need} mm and the current label gives {have} mm. Choose a wider size up to {widest} mm",
    },
    "print.label_code_too_wide_a4": {
        "ar": "الكود أطول من عرض الخانة: يحتاج {need} مم والخانة الحالية تعطي {have} مم. اختر شبكة بأعمدة أقل تصل إلى {widest} مم",
        "en": "The code is wider than the cell: it needs {need} mm and the current cell gives {have} mm. Choose a grid with fewer columns up to {widest} mm",
    },
    "print.label_code_too_wide_driver": {
        "ar": "الكود أطول من ورق الطابعة في ويندوز: يحتاج {need} مم والورق {have} مم. اختر ورقًا أعرض من «تفضيلات الطباعة» للطابعة في ويندوز",
        "en": "The code is wider than the printer's paper in Windows: it needs {need} mm and the paper is {have} mm. Choose a wider paper in the printer's «Printing preferences» in Windows",
    },
    "print.label_code_too_wide_max": {
        "ar": "الكود أطول من أوسع عرض متاح ({widest} مم): يحتاج {need} مم. قصّر كود الصنف ثم أعد الطباعة",
        "en": "The code is wider than the widest width available ({widest} mm): it needs {need} mm. Shorten the item code, then print again",
    },
    "count.expiry_invalid": {
        "ar": "صلاحية غير صحيحة: اكتب الصلاحية بالشكل شهر/سنة (مثل 10/27) أو امسحها",
        "en": "The expiry is not valid: type it as month/year (for example 10/27) or clear it",
    },
    # The delivery that still waits for its cash: the refusal and the return screen's note say the same
    # condition and the same next step, so both read from here (they differ only in register). Both carry
    # the screen path as {steps}, and the note's wording is Egyptian throughout.
    # The path is its own entry so the English sentence carries an English path, not an Arabic one.
    "path.delivery_cash_steps": {
        "ar": "شاشة البيع ← التوصيلات المفتوحة ← وصل المبلغ إلى الخزينة",
        "en": "Sales screen → Open deliveries → Money reached the drawer",
    },
    "sale.delivery_not_settled": {
        "ar": "لم تُسوَّ فاتورة التوصيل بعد: سجّل تسليم مبلغ التوصيل أولًا من: {steps}، ثم أجرِ المرتجع",
        "en": "The delivery invoice is not settled yet: record the delivery money first from: {steps}, then make the return",
    },
    "sale.delivery_not_settled_note": {
        "ar": "فاتورة التوصيل مااتقفلتش — سجّل تسليم مبلغ التوصيل الأول من: {steps}، وبعدها المرتجع",
        "en": "A delivery invoice is not closed yet — record the delivery money first from: {steps}, then the return",
    },
    "register.device_unbound": {
        "ar": "هذا الجهاز غير مربوط بخزينة: يدخل المالك أو المدير على هذا الجهاز بكلمة السر (لا الرقم السري)، ثم يفتح «هذا الجهاز» من شاشة «الشيفت» ويختار الخزينة ويضغط «اربط هذا الجهاز»",
        "en": "This device is not bound to a drawer: the owner or manager signs in on this device with the password (not the PIN), then opens «This device» from the Shift screen, picks the drawer and presses «Bind this device»",
    },
})

# Slice one of the second patch: refusals that named the fault and not the next step.
MESSAGES.update({
    "sale.refund_method_invalid": {
        "ar": "طريقة الاسترداد غير صحيحة: اختر نقدًا أو بطاقة أو تحويلًا أو على حساب العميل من شاشة «مرتجع واستبدال»",
        "en": "The refund method is not valid: choose cash, card, transfer or the customer's account on the Return and exchange screen",
    },
    "sale.period_required": {
        "ar": "اختر الفترة: اكتب تاريخ البداية وتاريخ النهاية ثم اعرض التقرير مرة أخرى",
        "en": "Choose the period: type the start date and the end date, then show the report again",
    },
    "customer.name_required": {
        "ar": "اسم العميل مطلوب: اكتبه في خانة الاسم من «العملاء والآجل» ثم احفظ",
        "en": "The customer name is required: type it in the name field on Customers and credit, then save",
    },
    "sale.exchange_reason_required": {
        "ar": "اكتب سبب الاستبدال: اكتبه في خانة السبب (ثلاثة أحرف على الأقل) قبل الحفظ",
        "en": "Type the exchange reason: write it in the reason field (three letters at least) before saving",
    },
    "sale.return_not_found": {
        "ar": "المرتجع غير موجود: افتح «مرتجع واستبدال» واختر المرتجع من القائمة ثم أعد المحاولة",
        "en": "The return was not found: open Return and exchange, pick the return from the list, then try again",
    },
    "sale.void_reason_required": {
        "ar": "اكتب سبب الإلغاء: اكتبه في خانة السبب (خمسة أحرف على الأقل) قبل الإلغاء",
        "en": "Type the void reason: write it in the reason field (five letters at least) before voiding",
    },
    "print.qr_too_long": {
        "ar": "نص رمز QR أطول من {limit} بايت: اختصر الرابط أو اكتب رقم واتساب قصيرًا ثم احفظ. الحرف العربي بايتان، فالرابط العربي يقف عند نحو {half} حرفًا",
        "en": "The QR text is longer than {limit} bytes: shorten the link or use a short WhatsApp number, then save. An Arabic letter is two bytes, so an Arabic link stops at about {half} characters",
    },
})

# Slice two, batch one: the four printing paths that still put a printer's own error text on the screen.
MESSAGES.update({
    "print.receipt_failed": {
        "ar": "الإيصال لم يطبع: الفاتورة محفوظة. راجع الطابعة (التشغيل، الورق، الاتصال) من «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج»، أو اطبع الفاتورة من المتصفح، ثم أعد المحاولة",
        "en": "The receipt did not print: the invoice is saved. Check the printer (power, paper, connection) in Program and backup → Receipt printer and drawer, or print the invoice from the browser, then try again",
    },
    # جزء ج (21/12): the receipt could not be drawn because this copy of the program cannot shape Arabic. It used
    # to answer «راجع الطابعة (التشغيل، الورق، الاتصال)» — a cable and a roll for a library that is not on the PC.
    "print.receipt_shaping_missing": {
        "ar": "الإيصال محتاج مكتبة تشكيل الحروف العربية، وهي غير موجودة في نسخة البرنامج على هذا الجهاز: "
              "الفاتورة محفوظة، اطبعها من صفحة الفاتورة على الشاشة",
        "en": "This copy of the program on this PC cannot join Arabic letters, so the receipt cannot be drawn here: "
              "the invoice is saved, print it from the invoice page on screen",
    },
    "print.receipt_too_long": {
        "ar": "الإيصال أطول من الحد المسموح للطابعة ({length} متر، والحد {limit} متر): الفاتورة محفوظة، اطبعها من صفحة الفاتورة على الشاشة",
        "en": "The receipt is longer than the printer can be given ({length} m, the limit {limit} m): the invoice is saved, print it from the invoice page on the screen",
    },
    "print.checkout_devices_failed": {
        "ar": "تعذر تجهيز الطباعة أو فتح الدرج: الفاتورة محفوظة. راجع «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج» ثم أعد المحاولة",
        "en": "The printing or the drawer could not be prepared: the invoice is saved. Check the printer and the drawer in Program and backup → Receipt printer and drawer, then try again",
    },
    "print.drawer_failed": {
        "ar": "لم يُفتح الدرج: تأكد أن الطابعة تعمل وورقها سليم، ثم افتح الدرج بمفتاحه وأعد المحاولة، وراجع «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج»",
        "en": "The drawer did not open: make sure the printer is on and the drawer is connected to it in Program and backup → Receipt printer and drawer, then open it with its key and try again",
    },
    "print.drawer_browser": {
        "ar": "الطباعة من المتصفح لا تفتح الدرج: اختر طابعة إيصال مباشرة من «البرنامج والنسخ الاحتياطي ← طابعة الإيصال والدرج»",
        "en": "Printing from the browser cannot open the drawer: choose a direct receipt printer in Program and backup → Receipt printer and drawer",
    },
    # Two fields, two sentences: in the F8 dialog «السبب» is a dropdown and the letters go in «التوضيح»,
    # so a sentence that sends the person to «السبب» for the letters points at a list they cannot type in.
    "print.drawer_note_required": {
        "ar": "اختر «أخرى» في خانة «السبب»، واكتب 3 أحرف على الأقل في خانة «التوضيح»، ثم أعد المحاولة",
        "en": "Choose Other in the Reason field, write at least 3 letters in the Explanation field, then try again",
    },
    "print.drawer_reason_required": {
        "ar": "اكتب سبب فتح الدرج (3 أحرف على الأقل) في خانة «السبب» ثم أعد المحاولة",
        "en": "Write why the drawer is being opened (at least 3 letters) in the reason field, then try again",
    },
    "print.labels_failed": {
        "ar": "الملصقات لم تُطبع: راجع طابعة الملصقات (التشغيل، الورق، الاتصال) من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات ← طابعة الملصقات»، أو اطبعها من المتصفح",
        "en": "The labels did not print: check the label printer (power, paper, connection) in Program and backup → Printed invoice and labels → Label printer, or print them from the browser",
    },
    # An empty list is refused earlier by the count sentence, so by the time this one is raised the person
    # did choose items and every one of them was skipped (hidden, or no longer in the catalogue).
    "print.items_required": {
        "ar": "الأصناف التي اخترتها لا يمكن طباعة ملصقاتها: الصنف قد يكون مخفيًا أو محذوفًا. حدّث شاشة «الأصناف» واختر أصنافًا ظاهرة ثم أعد الطباعة",
        "en": "The items you chose cannot have labels printed: an item may be hidden or deleted. Refresh the Items screen, choose items that are shown, then print again",
    },
})

# Batch two: the label settings and the calibration screen. The owner reads these on screen, so each one
# names the field or the section it is about.
MESSAGES.update({
    "print.receipt_not_completed": {
        "ar": "الإيصال يُطبع للفاتورة المكتملة أو الملغاة فقط: أتمم البيع أو ألغِ الفاتورة من شاشة «البيع» ثم اطبع الإيصال",
        "en": "A receipt prints only for a completed or voided invoice: complete the sale or cancel the invoice on the Sale screen, then print the receipt",
    },
    # Three different screens raise the label count refusal, so it is three sentences: the count field exists
    # only in the single-item dialog, and the bulk button «اطبع ملصقًا لكل صنف» has no count at all.
    "print.labels_no_items": {
        "ar": "لم تختر صنفًا: حدّد الأصناف التي تريد ملصقاتها من شاشة «الأصناف» ثم أعد الطباعة",
        "en": "No item is chosen: select the items you want labels for on the Items screen, then print again",
    },
    "print.label_count_too_many": {
        "ar": "الأصناف المختارة تحتاج أكثر من {max} ملصقًا: اختر أصنافًا أقل أو قلّل عدد الملصقات ثم أعد الطباعة",
        "en": "The items you chose need more than {max} labels: choose fewer items or lower the label count, then print again",
    },
    # the second question before a large or an unlikely label run (owner's note 18)
    "print.labels_confirm": {
        "ar": "عدد كبير من الملصقات: {total} ملصق.{lines}\nراجع العدد قبل الطباعة. تطبعهم؟",
        "en": "A large number of labels: {total}.{lines}\nCheck the count before printing. Print them?",
    },
    "print.labels_confirm_line": {
        "ar": "«{name}»: {count} ملصق",
        "en": "«{name}»: {count} labels",
    },
    "print.labels_confirm_line_stock": {
        "ar": "«{name}»: {count} ملصق، والموجود في المخزون {boxes} علبة",
        "en": "«{name}»: {count} labels, and {boxes} boxes in stock",
    },
    "print.label_count_invalid": {
        "ar": "عدد الملصقات غير صحيح: اكتب عددًا صحيحًا أكبر من صفر في خانة «العدد» ثم أعد الطباعة",
        "en": "The label count is not valid: write a whole number above zero in the Count field, then print again",
    },
    "print.label_type_required": {
        "ar": "اختر نوع طابعة الملصقات أولًا (تعريف ويندوز أو TSPL أو ZPL) من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات ← طابعة الملصقات»، ثم أعد التجربة",
        "en": "Choose the label printer type first (Windows driver, TSPL or ZPL) in Program and backup → Printed invoice and labels → Label printer, then try again",
    },
    "print.label_printer_required": {
        "ar": "لم تختر طابعة الملصقات: اخترها من «البرنامج والنسخ الاحتياطي ← شكل الفاتورة المطبوعة والملصقات ← طابعة الملصقات» ثم أعد المحاولة",
        "en": "No label printer is chosen: choose it in Program and backup → Printed invoice and labels → Label printer, then try again",
    },
    "print.label_driver_needs_windows": {
        "ar": "الطباعة عن طريق تعريف ويندوز تحتاج إلى طابعة ويندوز: اختر طابعة تبدأ بـ win: من «طابعة الملصقات»، أو غيّر النوع إلى TSPL أو ZPL",
        "en": "Printing through the Windows driver needs a Windows printer: choose a printer that starts with win: in Label printer, or change the type to TSPL or ZPL",
    },
    "print.label_variant_tspl_only": {
        "ar": "طرق الإرسال البديلة تعمل مع طابعات TSPL فقط: غيّر نوع الطابعة إلى TSPL من «طابعة الملصقات»، أو ارجع إلى الطريقة الافتراضية",
        "en": "The alternative send methods work with TSPL printers only: change the printer type to TSPL in Label printer, or go back to the default method",
    },
    "print.calibrate_in_windows": {
        "ar": "المعايرة من البرنامج لا تعمل مع تعريف ويندوز: اعمل المعايرة من «تفضيلات الطباعة» للطابعة في ويندوز أو من زر الطابعة نفسها، ثم أعد المحاولة",
        "en": "Calibration from the program does not work with the Windows driver: calibrate from the printer's Printing preferences in Windows or from the printer's own button, then try again",
    },
    "print.calibrate_tspl_only": {
        "ar": "المعايرة من البرنامج تعمل مع طابعات TSPL (Xprinter / TSC) فقط: غيّر نوع الطابعة إلى TSPL من «طابعة الملصقات»، أو اعمل المعايرة من الطابعة نفسها",
        "en": "Calibration from the program works with TSPL printers (Xprinter / TSC) only: change the printer type to TSPL in Label printer, or calibrate from the printer itself",
    },
    "print.calibrate_mode_invalid": {
        "ar": "طريقة المعايرة غير معروفة: اختر «sized» أو «auto» ثم أعد المحاولة",
        "en": "The calibration method is not known: choose sized or auto, then try again",
    },
    "print.calibrate_needs_gap": {
        "ar": "المعايرة تحتاج مسافة بين الملصقات 1 مم على الأقل: اكتب المسافة في «المسافة بين الملصقات» ثم أعد المحاولة",
        "en": "Calibration needs a gap of at least 1 mm between labels: write the gap in the label gap field, then try again",
    },
})

# Batch three: the items screen and the suppliers screen.
MESSAGES.update({
    "catalog.supplier_name_required": {
        "ar": "اسم المورد مطلوب: اكتبه في خانة «الاسم» بشاشة «الموردون وحساباتهم» ثم احفظ",
        "en": "The supplier name is required: write it in the name field on the Suppliers screen, then save",
    },
    "catalog.supplier_discount_invalid": {
        "ar": "نسبة الخصم غير صحيحة: اكتب نسبة من 0 إلى 100 في خانة خصم المورد ثم احفظ",
        "en": "The discount is not valid: write a percentage from 0 to 100 in the supplier discount field, then save",
    },
    "catalog.supplier_exists": {
        "ar": "هذا المورد مسجل بالفعل بنفس الاسم: افتحه من «الموردون وحساباتهم» وعدّل بياناته بدل إضافة مورد جديد",
        "en": "This supplier is already saved with the same name: open it on the Suppliers screen and edit it instead of adding a new one",
    },
    "catalog.supplier_invalid_data": {
        "ar": "بيانات المورد غير صحيحة: راجع الاسم ونسبة الخصم والهاتف بشاشة «الموردون وحساباتهم» ثم أعد الحفظ",
        "en": "The supplier data is not valid: check the name, discount and phone on the Suppliers screen, then save again",
    },
    "catalog.supplier_not_found": {
        "ar": "المورد غير موجود: أعد تحميل «الموردون وحساباتهم» واختر المورد من القائمة مرة أخرى",
        "en": "The supplier is not found: reload the Suppliers screen and pick the supplier from the list again",
    },
    "catalog.field_invalid": {
        "ar": "قيمة غير صحيحة في حقل «{field}»: اكتب رقمًا صحيحًا ثم أعد الحفظ",
        "en": "The value in the {field} field is not valid: write a whole number, then save again",
    },
    "catalog.pack_size_invalid": {
        "ar": "عدد الوحدات في العبوة غير صحيح: اكتب رقمًا 1 أو أكثر في خانة «عدد الوحدات في العبوة» ثم احفظ",
        "en": "The number of units in the pack is not valid: write 1 or more in the units-in-pack field, then save",
    },
    "catalog.price_not_erased": {
        "ar": "سعر الصنف لا يُمسح: اكتب السعر الجديد في خانة «السعر» أو أعده كما كان، ثم احفظ",
        "en": "An item's price is not erased: write the new price in the price field, or put it back as it was, then save",
    },
    "catalog.price_negative": {
        "ar": "السعر لا يكون بالسالب: اكتب سعرًا صفرًا أو أكثر في خانة «السعر» ثم احفظ",
        "en": "The price cannot be negative: write a price of zero or more in the price field, then save",
    },
    "catalog.item_name_required": {
        "ar": "اسم الصنف مطلوب: اكتب الاسم العربي أو الإنجليزي في شاشة «الأصناف» ثم احفظ",
        "en": "The item name is required: write the Arabic or the English name on the Items screen, then save",
    },
    "catalog.pack_size_locked": {
        "ar": "لا يمكن تغيير عدد الوحدات في العبوة لصنف له حركات مخزون: صحح الرصيد من شاشة «الجرد» أولًا، أو أنشئ صنفًا جديدًا",
        "en": "The units in the pack cannot be changed for an item that has stock movements: correct the balance on the Stock count screen first, or add a new item",
    },
    "catalog.item_exists": {
        "ar": "الصنف موجود بالفعل بنفس الاسم والتركيز والشكل والعبوة: افتحه من «الأصناف» وعدّل رصيده أو سعره بدل إضافة صنف جديد",
        "en": "The item already exists with the same name, strength, form and pack: open it on the Items screen and change its stock or price instead of adding a new one",
    },
    "catalog.code_used": {
        "ar": "الكود مستخدم لصنف آخر: اكتب كودًا مختلفًا، أو امسح الكود واترك الباركود يعرّف الصنف",
        "en": "The code is already used by another item: write a different code, or clear it and let the barcode identify the item",
    },
    "catalog.price_required": {
        "ar": "لا يُحفظ الصنف بدون سعر جمهور: اكتب سعر الجمهور للعبوة، أو اختر «الصنف بدون سعر» إن لم يكن له سعر (عينة أو هدية)، أو اختر له «خدمة»",
        "en": "An item is not saved without a public price: write the pack's public price, or choose 'Item has no price' if it has none (a sample or a gift), or choose 'Service' for it",
    },
    "catalog.price_permission_required": {
        "ar": "لا يُحفظ الصنف بدون سعر جمهور، وكتابته محتاجة صلاحية تعديل السعر: اطلب من المالك أو المدير إضافته",
        "en": "An item is not saved without a public price, and writing it needs the price-editing permission: ask the owner or a manager to add it",
    },
    "catalog.no_price_with_price": {
        "ar": "«الصنف بدون سعر» لا يُجمع مع سعر: امسح السعر أو أزل العلامة، ثم احفظ",
        "en": "'Item has no price' cannot be combined with a price: clear the price or remove the tick, then save",
    },
    "catalog.item_duplicate_on_edit": {
        "ar": "هذا التعديل يجعل الصنف مكررًا مع صنف آخر: غيّر الاسم أو التركيز أو العبوة، أو عدّل الصنف الآخر من «الأصناف»",
        "en": "This change makes the item a duplicate of another one: change the name, strength or pack, or edit the other item on the Items screen",
    },
})

# Batch four: stock movements, contracts, customers and transfer proofs.
MESSAGES.update({
    "inventory.qty_invalid": {
        "ar": "الكمية غير صحيحة: اكتب عددًا صحيحًا غير صفري في خانة الكمية ثم أعد الحفظ",
        "en": "The quantity is not valid: write a whole number other than zero in the quantity field, then save again",
    },
    "inventory.branch_not_found": {
        "ar": "الفرع غير موجود: أعد تحميل الصفحة واختر الفرع مرة أخرى، أو اطلب من المالك إضافته",
        "en": "The branch is not found: reload the page and pick the branch again, or ask the owner to add it",
    },
    "inventory.batch_item_mismatch": {
        "ar": "التشغيلة المختارة لا تخص هذا الصنف: أعد تحميل الشاشة واختر التشغيلة من تشغيلات الصنف",
        "en": "The chosen batch does not belong to this item: reload the screen and pick the batch from this item's batches",
    },
    "inventory.expiry_date_invalid": {
        "ar": "تاريخ الصلاحية غير صحيح: اكتبه بالشكل سنة-شهر-يوم (مثل 2027-10-31) ثم أعد الحفظ",
        "en": "The expiry date is not valid: write it as year-month-day (for example 2027-10-31), then save again",
    },
    "contract.name_required": {
        "ar": "اكتب اسم الجهة (شركة، نقابة، نادٍ…) في خانة «الاسم» من «العملاء والآجل ← التعاقدات» ثم احفظ",
        "en": "Write the name of the party (company, union, club…) in the name field on Customers and credit → Contracts, then save",
    },
    "contract.discount_range": {
        "ar": "الخصم من 0 إلى 50%: اكتب النسبة في خانتي خصم المحلي وخصم المستورد ثم احفظ",
        "en": "The discount is 0 to 50%: write the percentage in the local discount and the imported discount fields, then save",
    },
    "contract.choose": {
        "ar": "اختر التعاقد من قائمة التعاقدات ثم أعد المحاولة",
        "en": "Choose the contract from the contracts list, then try again",
    },
    "customer.phone_taken": {
        "ar": "هذا الرقم مسجل بالفعل لعميل آخر: افتح ملف العميل من «العملاء والآجل» وعدّل رقمه، أو اكتب رقمًا آخر",
        "en": "This number is already saved for another customer: open the customer's file on Customers and credit and change it, or write another number",
    },
    "customer.nothing_in_stock": {
        "ar": "لا يتوفر أي صنف من الطلب الشهري: راجع «النواقص» أو اطلب من الموردين ثم أعد المحاولة",
        "en": "None of the monthly-order items is in stock: check Shortages or order from the suppliers, then try again",
    },
    "attach.file_type": {
        "ar": "الملف لازم يكون صورة (JPG أو PNG أو WEBP) أو PDF: اختر ملفًا آخر ثم ارفعه مرة أخرى",
        "en": "The file has to be an image (JPG, PNG or WEBP) or a PDF: choose another file and upload it again",
    },
    "upload.picture_unreadable": {
        "ar": "هذه الصورة لا تُفتح، ملفها ناقص أو تالف: التقطها مرة أخرى أو احفظها من جديد ثم ارفعها",
        "en": "This picture does not open, its file is incomplete or damaged: take it again or save it again, then upload it",
    },
    "upload.picture_dimensions": {
        "ar": "أبعاد الصورة أكبر مما يعرضه الجهاز: التقطها بدقة أقل ثم ارفعها",
        "en": "The picture is wider and higher than this PC can show: take it at a lower resolution, then upload it",
    },
    "upload.pdf_unreadable": {
        "ar": "ملف PDF هذا ناقص أو تالف ولا يُفتح: احفظه من جديد ثم ارفعه",
        "en": "This PDF is incomplete or damaged and does not open: save it again, then upload it",
    },
    "upload.pdf_heavy": {
        "ar": "ملف PDF هذا فيه رسوم أكثر بكثير مما في أي فاتورة: صوّر الفاتورة وارفع الصورة، أو اطلب من المورد ملف Excel",
        "en": "This PDF draws far more than any invoice does: take a photo of the invoice and upload it, or ask the supplier for an Excel file",
    },
    "attach.problem_required": {
        "ar": "اكتب المشكلة (مثل: المبلغ لم يصل أو المبلغ أقل) في خانة الملاحظة بشاشة «مراجعة التحويلات» ثم أعد الحفظ",
        "en": "Write the problem (for example: the amount did not arrive, or it is short) in the note field on the Transfers review screen, then save again",
    },
    "attach.amount_invalid": {
        "ar": "اكتب المبلغ الذي وصل فعلًا في خانة «المبلغ الذي وصل»: أكبر من صفر ولا يزيد عن مبلغ التحويل",
        "en": "Write the amount that actually arrived in the amount-received field: more than zero and not more than the transfer amount",
    },
})

# Batch five: the sale screen itself — credit limit, delivery, payments, discounts and returns.
MESSAGES.update({
    "sale.credit_limit_negative": {
        "ar": "حد الآجل لا يكون بالسالب: اكتب صفرًا أو مبلغًا أكبر في خانة «حد الآجل» بشاشة «العملاء والآجل» ثم احفظ",
        "en": "The credit limit cannot be negative: write zero or more in the credit limit field on Customers and credit, then save",
    },
    "sale.delivery_details": {
        "ar": "فاتورة التوصيل تحتاج عنوانًا أو رقم هاتف: اكتب أحدهما في بيانات التوصيل على «شاشة البيع» ثم أكمل البيع",
        "en": "A delivery invoice needs an address or a phone number: write one of them in the delivery details on the Sale screen, then complete the sale",
    },
    "sale.channel_card_required": {
        "ar": "اختر الجهاز الذي تم عليه الدفع بالبطاقة من قائمة الدفع ثم أعد المحاولة",
        "en": "Choose the card device the payment went through from the payment list, then try again",
    },
    "sale.channel_wallet_required": {
        "ar": "اختر المحفظة أو طريقة التحويل التي تم عليها الدفع من قائمة الدفع ثم أعد المحاولة",
        "en": "Choose the wallet or transfer method the payment went through from the payment list, then try again",
    },
    "sale.item_discount_exceeds": {
        "ar": "الخصم {discount} ج أكبر من قيمة الصنف {gross} ج: قلّل الخصم الأول ثم أعد المحاولة",
        "en": "The discount {discount} EGP is bigger than the item value {gross} EGP: lower the discount first, then try again",
    },
    "sale.discount_past_line": {
        "ar": "«{name}»: الخصم المكتوب عليه {discount} ج أصبح أكبر من قيمته {gross} ج: عدّل خصمه الأول ثم أعد المحاولة",
        "en": "“{name}”: the discount written on it, {discount} EGP, is now bigger than its value, {gross} EGP: change its discount first, then try again",
    },
    "sale.invoice_discount_exceeds": {
        "ar": "خصم الفاتورة {discount} ج أكبر من قيمتها {left} ج: قلّل الخصم الأول ثم أعد المحاولة",
        "en": "The invoice discount {discount} EGP is bigger than what is left {left} EGP: lower the discount first, then try again",
    },
    "sale.credit_part_not_cash": {
        "ar": "هذا الجزء من الفاتورة كان آجلًا على حساب العميل فلا يُرد {how} (الحد الأقصى {can} ج)؛ أعد الباقي على حساب العميل",
        "en": "This part of the invoice was credit on the customer's account, so it cannot be refunded {how} (at most {can} EGP); return the rest to the customer's account",
    },
    "sale.cash_given_short": {
        "ar": "المبلغ الذي دفعه العميل {given} ج أقل من الجزء النقدي المستحق {cash} ج من إجمالي الفاتورة {total} ج. صحّح المبلغ أو قسّم الدفع ثم أتمم البيع",
        "en": "The amount the customer paid, {given} EGP, is less than the cash part still due, {cash} EGP, out of an invoice total of {total} EGP. Correct the amount or split the payment, then complete the sale",
    },
    "sale.cash_override_needs_approval": {
        "ar": "رد مبلغ البطاقة أو التحويل نقدًا يحتاج الرقم السري للمالك أو المدير وسببًا مكتوبًا: اطلب الموافقة من زر الاعتماد ثم أعد المحاولة",
        "en": "Refunding a card or transfer amount in cash needs the owner's or manager's PIN and a written reason: ask for the approval from the approve button, then try again",
    },
    "sale.totals_managers_only": {
        "ar": "فواتير الأيام السابقة وإجمالي المبيعات للمدير والمالك فقط: ادخل بحساب المدير أو المالك، أو اعرض فواتير اليوم فقط",
        "en": "Invoices of earlier days and the sales total are for the manager and the owner only: sign in as the manager or the owner, or show today's invoices only",
    },
    "sale.date_invalid": {
        "ar": "التاريخ غير صحيح: اكتبه بالشكل سنة-شهر-يوم (مثل 2026-12-06) ثم اعرض مرة أخرى",
        "en": "The date is not valid: write it as year-month-day (for example 2026-12-06), then show it again",
    },
})

# Batch six, first half: the accounts, the opening balance and the count.
MESSAGES.update({
    "money.account_name_required": {
        "ar": "اكتب اسم الحساب (حرفان على الأقل) في خانة «الاسم» من «الخزينة الرئيسية والحسابات» ثم احفظ",
        "en": "Write the account name (at least two letters) in the name field on Main treasury and accounts, then save",
    },
    "money.account_kind_invalid": {
        "ar": "نوع الحساب غير صحيح: اختر النوع من القائمة (خزينة أو بنك أو محفظة أو حساب آخر) ثم احفظ",
        "en": "The account type is not valid: choose the type from the list (treasury, bank, wallet or another account), then save",
    },
    "money.account_exists": {
        "ar": "يوجد حساب بالاسم نفسه: افتحه من «الخزينة الرئيسية والحسابات» وعدّله، أو اكتب اسمًا مختلفًا",
        "en": "An account with that name exists: open it on Main treasury and accounts and edit it, or write a different name",
    },
    "money.treasury_exists": {
        "ar": "الخزينة الرئيسية موجودة بالفعل: افتحها من «الخزينة الرئيسية والحسابات» وعدّل رصيدها بدل إنشاء واحدة جديدة",
        "en": "The main treasury already exists: open it on Main treasury and accounts and change its balance instead of adding a new one",
    },
    "money.account_unknown": {
        "ar": "الحساب غير معروف: أعد تحميل «الخزينة الرئيسية والحسابات» واختر الحساب من القائمة مرة أخرى",
        "en": "The account is not known: reload Main treasury and accounts and pick the account from the list again",
    },
    # ---- قنوات الدفع (المدفوعات): الاسم والنوع والتكرار
    "money.channel_name": {
        "ar": "اسم قناة الدفع مطلوب (حرفان على الأقل) ونوعها بطاقة أو تحويل: عدّل في شاشة قنوات الدفع ثم احفظ",
        "en": "A payment channel needs a name of at least two letters and a type, card or transfer: fix it in the payment channels screen, then save",
    },
    "money.channel_not_found": {
        "ar": "قناة الدفع غير موجودة: أعد فتح شاشة قنوات الدفع واخترها من القائمة مرة أخرى",
        "en": "That payment channel was not found: reopen the payment channels screen and choose it from the list again",
    },
    "money.channel_exists": {
        "ar": "يوجد قناة دفع بهذا الاسم: اختر اسمًا آخر في شاشة قنوات الدفع ثم احفظ",
        "en": "A payment channel with this name already exists: choose another name in the payment channels screen, then save",
    },
    "money.opening_owner_only": {
        "ar": "الرصيد الافتتاحي للمالك وحده: ادخل بحساب المالك ثم أعد المحاولة",
        "en": "The opening balance is for the owner only: sign in as the owner, then try again",
    },
    "money.opening_source_invalid": {
        "ar": "مصدر الرصيد الافتتاحي غير صحيح: اختر المصدر من القائمة ثم احفظ",
        "en": "The opening balance source is not valid: choose the source from the list, then save",
    },
    "money.opening_adjust_owner_only": {
        "ar": "تسوية الرصيد الافتتاحي للمالك وحده: ادخل بحساب المالك ثم أعد المحاولة",
        "en": "Adjusting the opening balance is for the owner only: sign in as the owner, then try again",
    },
    "money.account_has_movements": {
        "ar": "حساب «{name}» عليه حركات: الرصيد الافتتاحي لا يُسجَّل بعدها، سجّل الفرق بالجرد من «الخزينة الرئيسية والحسابات»",
        "en": "The account «{name}» already has movements: an opening balance cannot be recorded after them, so record the difference with a count from Main treasury and accounts",
    },
    "money.opening_negative": {
        "ar": "الرصيد الافتتاحي لـ«{name}» بالسالب والحساب لا يسمح بالسالب: اكتب مبلغًا صفرًا أو أكبر، أو اسمح بالسالب في إعداد الحساب",
        "en": "The opening balance of «{name}» is negative and the account does not allow a negative balance: write zero or more, or allow negative on the account",
    },
    "money.count_invalid": {
        "ar": "المبلغ المعدود غير صحيح: اكتب مبلغًا صفرًا أو أكبر في خانة «المبلغ المعدود» ثم احفظ",
        "en": "The counted amount is not valid: write zero or more in the counted amount field, then save",
    },
    "count.page_invalid": {
        "ar": "رقم الصفحة غير صحيح: ابدأ من الصفحة الأولى في شاشة الجرد ثم تنقّل من هناك",
        "en": "The page number is not valid: start from the first page in the stock count screen, then page from there",
    },
})
MESSAGES.update({
    "catalog.stock_price_mode": {
        "ar": "اختر طريقة تسعير الرصيد الحالي",
        "en": "Choose how to price the current stock",
    },
    "catalog.stock_price_batches": {
        "ar": "اختر من التشغيلات المعروضة",
        "en": "Choose from the batches shown",
    },
    "catalog.reprice_not_found": {
        "ar": "هذا التعديل غير موجود",
        "en": "This price change was not found",
    },
    "catalog.reprice_already_reverted": {
        "ar": "تم التراجع عن هذا التعديل من قبل",
        "en": "This price change was already reverted",
    },
    "catalog.stock_price_left_one": {
        "ar": "السعر الجديد {price} ج حُفظ على بطاقة الصنف فقط. الرصيد الموجود (تشغيلة واحدة) ما زال يُباع بسعره القديم ({prices} ج)",
        "en": "The new price {price} EGP was saved on the item card only. The stock on the shelf (one lot) still sells at its old price ({prices} EGP)",
    },
    "catalog.stock_price_left_one_off": {
        "ar": "السعر الجديد {price} ج حُفظ على بطاقة الصنف فقط. الرصيد الموجود (تشغيلة واحدة) ما زال يُباع بسعره القديم ({prices} ج). لتغيير سعر الرصيد أيضًا: فعّل «تطبيق السعر الجديد على الرصيد الموجود» من الإعدادات ثم عدّل السعر مرة أخرى",
        "en": "The new price {price} EGP was saved on the item card only. The stock on the shelf (one lot) still sells at its old price ({prices} EGP). To change the stock price too: turn on «Apply the new price to the stock on the shelf» in Settings and edit the price again",
    },
    "catalog.stock_price_left_many": {
        "ar": "السعر الجديد {price} ج حُفظ على بطاقة الصنف فقط. الرصيد الموجود ({n} تشغيلة) ما زال يُباع بسعره القديم ({prices} ج)",
        "en": "The new price {price} EGP was saved on the item card only. The stock on the shelf ({n} lots) still sells at its old price ({prices} EGP)",
    },
    "catalog.stock_price_left_many_off": {
        "ar": "السعر الجديد {price} ج حُفظ على بطاقة الصنف فقط. الرصيد الموجود ({n} تشغيلة) ما زال يُباع بسعره القديم ({prices} ج). لتغيير سعر الرصيد أيضًا: فعّل «تطبيق السعر الجديد على الرصيد الموجود» من الإعدادات ثم عدّل السعر مرة أخرى",
        "en": "The new price {price} EGP was saved on the item card only. The stock on the shelf ({n} lots) still sells at its old price ({prices} EGP). To change the stock price too: turn on «Apply the new price to the stock on the shelf» in Settings and edit the price again",
    },
    "catalog.stock_price_required": {
        "ar": "الصنف له رصيد حالي: اختر هل يتغير سعره مع سعر الجمهور قبل الحفظ",
        "en": "This item has stock on the shelf: choose whether its price follows the public price before saving",
    },
    "catalog.reprice_not_latest": {
        "ar": "التراجع متاح لآخر تعديل سعر فقط",
        "en": "Only the latest price change can be reverted",
    },
})

# A customer marked «آجل فقط» (owner 14/12/2026): credit_only.py.
MESSAGES.update({
    "credit_only.refused": {
        "ar": "هذا العميل «آجل فقط»: سجّل الفاتورة آجل على حسابه. قبول دفع آخر يحتاج موافقة المالك أو المدير وسببًا مكتوبًا",
        "en": "This customer is credit only: put the invoice on his account. Any other payment needs the owner's or a manager's approval and a written reason",
    },
    "credit_only.flag_invalid": {
        "ar": "قيمة «آجل فقط» غير صحيحة: فعّل الاختيار أو أزله من صفحة العميل ثم احفظ",
        "en": "The credit-only value is not valid: tick or clear the box on the customer page, then save",
    },
    "credit_only.needs_limit": {
        "ar": "عميل «آجل فقط» يحتاج حد آجل أكبر من صفر، وإلا رُفضت كل فواتيره: اكتب حد الآجل أولًا ثم احفظ",
        "en": "A credit-only customer needs a credit limit above zero, or every invoice of his would be refused: set the credit limit first, then save",
    },
    "credit_only.notify_title": {
        "ar": "دفع غير الآجل لعميل «آجل فقط» — فاتورة {no}",
        "en": "Non-credit payment for a credit-only customer — invoice {no}",
    },
    "credit_only.notify_body": {
        "ar": "قُبل {amount} ج بغير الآجل. السبب: {reason}",
        "en": "{amount} EGP was accepted other than on credit. Reason: {reason}",
    },
})

# A delivery invoice saved as cash by mistake, corrected to credit on the customer's account (owner 14/12/2026).
MESSAGES.update({
    "delivery_credit.reason_required": {
        "ar": "اكتب سبب التصحيح في خمسة حروف على الأقل، ثم أعد المحاولة",
        "en": "Write the reason for the correction, five characters at least, then try again",
    },
    "delivery_credit.confirm_invalid": {
        "ar": "تأكيد تجاوز حد الآجل غير صحيح: أعد المحاولة من زر «حوّل النقدي إلى آجل» في صفحة الفاتورة",
        "en": "The credit-limit confirmation is not valid: try again from the Move cash to credit button on the invoice page",
    },
    "delivery_credit.already_done": {
        "ar": "هذه الفاتورة تم تصحيحها إلى آجل من قبل: راجع حساب العميل في «العملاء والآجل»",
        "en": "This invoice was already corrected to credit: check the customer's account in Customers and credit",
    },
    "delivery_credit.not_completed": {
        "ar": "التصحيح إلى آجل لفاتورة مكتملة فقط: هذه الفاتورة معلقة أو ملغاة",
        "en": "Only a completed invoice can be corrected to credit: this invoice is a draft or voided",
    },
    "delivery_credit.not_delivery": {
        "ar": "التصحيح إلى آجل لفواتير التوصيل فقط: هذه الفاتورة ليست توصيلًا قائمًا",
        "en": "Only a delivery invoice can be corrected to credit: this invoice is not an active delivery",
    },
    "delivery_credit.no_cash": {
        "ar": "لا يوجد مبلغ نقدي في هذه الفاتورة لتحويله إلى آجل",
        "en": "This invoice has no cash amount to move to credit",
    },
    "delivery_credit.no_customer": {
        "ar": "الفاتورة بدون عميل: التصحيح إلى آجل يحتاج فاتورة مسجّلة باسم عميل، ولا يمكن إضافة عميل لفاتورة مكتملة",
        "en": "The invoice has no customer: a correction to credit needs an invoice saved for a customer, and a customer cannot be added to a completed invoice",
    },
    "delivery_credit.has_return": {
        "ar": "الفاتورة عليها مرتجع: لا يمكن تصحيح طريقة دفعها. راجع المرتجع في صفحة الفاتورة أولًا",
        "en": "The invoice has a return: its payment cannot be corrected. Check the return on the invoice page first",
    },
    "delivery_credit.needs_review": {
        "ar": "مبالغ هذه الفاتورة لا تطابق خطأ «نقدي مع مندوب التوصيل» المعتاد، فلم يُغيَّر شيء: أبلغ المالك لمراجعتها",
        "en": "This invoice's amounts do not match the usual cash-with-the-courier mistake, so nothing was changed: tell the owner to review it",
    },
    "delivery_credit.over_limit": {
        "ar": "رصيد العميل {balance} ج، وبعد إضافة {amount} ج يتجاوز حد الآجل {limit} ج. أكّد التجاوز لإتمام التصحيح، وسيُبلَّغ المالك",
        "en": "The customer's balance is {balance} EGP, and adding {amount} EGP passes the credit limit of {limit} EGP. Confirm to finish the correction; the owner will be told",
    },
    "delivery_credit.ledger_note": {
        "ar": "تصحيح طريقة دفع فاتورة التوصيل {no}: من نقدي مع مندوب التوصيل إلى آجل — {reason}",
        "en": "Payment correction of delivery invoice {no}: from cash with the courier to credit — {reason}",
    },
    "delivery_credit.drawer_note": {
        "ar": "عكس مبلغ توصيل الفاتورة {no} المسجّل بالخطأ (المبلغ لم يصل؛ الفاتورة أصبحت آجل) — {reason}",
        "en": "Reversal of the delivery cash of invoice {no} recorded by mistake (the cash never came; the invoice is now on credit) — {reason}",
    },
    "delivery_credit.notify_title": {
        "ar": "تصحيح فاتورة التوصيل {no} من نقدي إلى آجل",
        "en": "Delivery invoice {no} corrected from cash to credit",
    },
    "delivery_credit.notify_body": {
        "ar": "أُضيف {amount} ج إلى حساب العميل. السبب: {reason}.",
        "en": "{amount} EGP was added to the customer's account. Reason: {reason}.",
    },
    "delivery_credit.notify_reversed": {
        "ar": "خرج {amount} ج من متوقع الخزينة في الشيفت المفتوح الذي سُجّل فيه المبلغ بالخطأ.",
        "en": "{amount} EGP left the expected cash of the open shift that had recorded it by mistake.",
    },
    "delivery_credit.notify_closed": {
        "ar": "الشيفت الذي سُجّل فيه المبلغ بالخطأ مغلق: أرقامه لا تتغير، و{amount} ج من فرقه المسجّل سببه هذه الفاتورة. لم يتغير شيء في خزينة اليوم.",
        "en": "The shift that recorded the cash by mistake is closed: its figures do not change, and {amount} EGP of its recorded difference is this invoice. Today's drawer was not touched.",
    },
    "delivery_credit.notify_over_limit": {
        "ar": "رصيد العميل أصبح {balance} ج وهو فوق حد الآجل {limit} ج.",
        "en": "The customer's balance is now {balance} EGP, above the credit limit of {limit} EGP.",
    },
    "delivery_credit.hunt_hint": {
        "ar": "{amount} ج من الفرق سببه مبلغ توصيل سُجّل بالخطأ في هذا الشيفت ثم صُحّح إلى آجل ({n} فاتورة): ليس عجزًا حقيقيًا",
        "en": "{amount} EGP of the difference is delivery cash recorded by mistake in this shift and later corrected to credit ({n} invoices): not a real shortage",
    },
})

# The first screen a buyer of the program sees: sign-in. Its refusals were typed inline, so an English
# screen read them in Arabic (daily review 21/12, part C). The Arabic here is the same sentence, character
# for character, so no existing screen or test changes; the English half is what the English screen reads.
MESSAGES.update({
    "auth.invalid_credentials": {
        "ar": "اسم المستخدم أو كلمة المرور غير صحيحة",
        "en": "Wrong username or password",
    },
    "auth.session_expired": {
        "ar": "انتهت الجلسة، سجّل الدخول مرة أخرى",
        "en": "Your session has ended: sign in again",
    },
    "auth.invalid_pin": {
        "ar": "الرقم السري غير صحيح",
        "en": "Wrong PIN",
    },
    "auth.current_password_wrong": {
        "ar": "كلمة المرور غير صحيحة",
        "en": "Wrong password",
    },
    "api.internal": {
        "ar": "حدث خطأ غير متوقع",
        "en": "Something went wrong",
    },
    "auth.sign_in_first": {
        "ar": "سجّل الدخول أولًا",
        "en": "Sign in first",
    },
    "auth.password_sign_in": {
        "ar": "سجّل الدخول بكلمة المرور",
        "en": "Sign in with your password",
    },
    "auth.current_password_wrong_full": {
        "ar": "كلمة المرور الحالية غير صحيحة",
        "en": "The current password is not correct",
    },
    "auth.pin_length": {
        "ar": "الرقم السري من 4 إلى 6 أرقام",
        "en": "The PIN is 4 to 6 digits",
    },
    "auth.pin_weak": {
        "ar": "هذا الرقم السري سهل التخمين، اختر غيره",
        "en": "That PIN is too easy to guess: choose another",
    },
    "auth.password_easy": {
        "ar": "كلمة المرور سهلة التخمين: اكتب كلمتين مختلفتين وبعدهما أرقام. الأرقام وحدها أو اسم المستخدم لا تكفي",
        "en": "That password is too easy to guess: type two different words followed by digits. Digits alone or the user name are not enough",
    },
    # ------------------------------------------- الإيصال بلغة العميل (جزء ج، 21/12)
    "print.receipt_lang_invalid": {
        "ar": "لغة الإيصال: عربي أو إنجليزي",
        "en": "The receipt language is Arabic or English",
    },
})

# Part A pass (21/12/2026): the printer settings and the logo. Each sentence uses the screen's own
# words for the control it is about, copied from app.js and app/web/i18n-en.js, and names the page
# «شكل الإيصال» / «Receipt layout».
MESSAGES.update({    "print.label_barcode_source_invalid": {
        "ar": "الباركود على الملصق غير معروف: اختر «كود الصنف» أو «الكود الدولي» في «شكل الإيصال» ثم أعد المحاولة",
        "en": "Barcode on the label is not known: choose «item code» or «international code» in «Receipt layout», then try again",
    },    "print.label_shift_invalid": {
        "ar": "تحريك الطباعة خارج المدى: المسموح {limit} مم لأعلى أو لأسفل، واكتب رقمًا واحدًا في «تحريك الطباعة لأعلى/لأسفل» في «شكل الإيصال»",
        "en": "Move the print up/down is out of range: {limit} mm up or down is allowed; type one number in «Move the print up/down (mm)» in «Receipt layout»",
    },    "print.label_variant_invalid": {
        "ar": "طريقة إرسال الملصق غير معروفة: اختر واحدة من القائمة في «طابعة الملصقات» في «شكل الإيصال» ثم أعد المحاولة",
        "en": "Label send method is not known: choose one from the list under «Label printer» in «Receipt layout», then try again",
    },    "print.label_a4_grid_invalid": {
        "ar": "شبكة ورق A4 غير صحيحة: اكتب الأعمدة × الصفوف في «شبكة ورق A4 (أعمدة × صفوف)» في «شكل الإيصال»، مثل 6x24",
        "en": "A4 sheet grid is not valid: type columns × rows in «A4 sheet grid (columns × rows)» in «Receipt layout», such as 6x24",
    },    "print.label_rows_invalid": {
        "ar": "عدد الملصقات في صفحة ويندوز غير صحيح: اختر من 1 إلى 4 في «شكل الإيصال»",
        "en": "Labels per Windows page is not valid: choose between 1 and 4 in «Receipt layout»",
    },    "print.label_flip_invalid": {
        "ar": "«اقلب الملصق (إذا طُبع مقلوبًا)» غير محدد: اختره أو اتركه فارغًا في «شكل الإيصال»",
        "en": "«Flip the label (if it prints upside down)» is not set: tick it or leave it empty in «Receipt layout»",
    },    "print.target_invalid": {
        "ar": "مكان الطابعة غير صحيح: اكتب عنوان شبكة مثل tcp:192.168.1.50:9100 أو طابعة ويندوز مثل {example} في «مكان الطابعة» في «شكل الإيصال»",
        "en": "Printer location is not valid: type a network address such as tcp:192.168.1.50:9100, or a Windows printer such as {example}, in «Printer location» in «Receipt layout»",
    },    "print.driver_needs_windows_printer": {
        "ar": "عن طريق تعريف الطابعة في ويندوز يحتاج طابعة ويندوز: اختر «النوع» = «عن طريق تعريف الطابعة في ويندوز» مع مكان طابعة يبدأ بـ win: في «شكل الإيصال»",
        "en": "«Windows printer driver» needs a Windows printer: set «Type» to «Windows printer driver» with a printer location that starts with win: in «Receipt layout»",
    },    "print.paper_invalid": {
        "ar": "مقاس ورق الإيصال غير صحيح: اختر 80 مم أو 58 مم في «شكل الإيصال»",
        "en": "Receipt paper width is not valid: choose 80 mm or 58 mm in «Receipt layout»",
    },    "print.template_invalid": {
        "ar": "قالب الإيصال غير معروف: اختر قالبًا من القائمة في «شكل الإيصال»",
        "en": "Receipt template is not known: choose one from the list in «Receipt layout»",
    },    "print.names_language_invalid": {
        "ar": "أسماء الأصناف غير صحيحة: اختر إنجليزي أو عربي أو الاثنان في «شكل الإيصال»",
        "en": "Item names is not valid: choose English, Arabic or both in «Receipt layout»",
    },    "print.label_fields_invalid": {
        "ar": "حقول الملصق غير صحيحة: اختر الحقول التي تريدها تحت «شكل الملصق» في «شكل الإيصال» ثم أعد المحاولة",
        "en": "Label fields are not valid: tick the fields you want under «Label layout» in «Receipt layout», then try again",
    },    "print.label_text_lang_invalid": {
        "ar": "لغة بيانات الملصق غير صحيحة: اختر عربي أو إنجليزي في «شكل الإيصال»",
        "en": "Label text language is not valid: choose Arabic or English in «Receipt layout»",
    },    "print.label_printer_kind_invalid": {
        "ar": "نوع طابعة الملصقات غير معروف: اختر «النوع» من القائمة في «طابعة الملصقات» في «شكل الإيصال»",
        "en": "Label printer type is not known: choose «Type» from the list under «Label printer» in «Receipt layout»",
    },    "print.label_dpi_invalid": {
        "ar": "دقة الطابعة غير صحيحة: اختر 203 أو 300 في «شكل الإيصال»",
        "en": "Printer resolution is not valid: choose 203 or 300 in «Receipt layout»",
    },    "print.label_gap_invalid": {
        "ar": "المسافة بين الملصقات غير صحيحة: اكتب من 0 إلى 10 مم في «شكل الإيصال»",
        "en": "Gap between labels is not valid: type 0 to 10 mm in «Receipt layout»",
    },    "print.auto_receipt_min_invalid": {
        "ar": "«من مبلغ (ج)» غير صحيح: اكتب المبلغ بالجنيه، وصفر يعني كل الفواتير، في «شكل الإيصال»",
        "en": "«From amount (EGP)» is not valid: type the amount in pounds, where zero means every invoice, in «Receipt layout»",
    },    "print.drawer_timing_invalid": {
        "ar": "توقيت فتح الدرج مع الإيصال غير صحيح: اختر قبل الإيصال أو مع الإيصال أو بعد الإيصال في «شكل الإيصال»",
        "en": "When the drawer opens with the receipt is not valid: choose before the receipt, with the receipt or after the receipt in «Receipt layout»",
    },    "print.time_format_invalid": {
        "ar": "شكل الوقت غير صحيح: اختر 12 ساعة أو 24 ساعة في «شكل الإيصال»",
        "en": "Time format is not valid: choose 12 hours or 24 hours in «Receipt layout»",
    },    "print.copies_invalid": {
        "ar": "عدد النسخ غير صحيح: اختر من 1 إلى 3 في «شكل الإيصال»",
        "en": "Copies is not valid: choose between 1 and 3 in «Receipt layout»",
    },    "print.lines_invalid": {
        "ar": "سطور الإيصال غير صحيحة: اكتب كل سطر في خانته (سطر 1، سطر 2، آخر سطر) في «شكل الإيصال» ثم أعد المحاولة",
        "en": "Receipt lines are not valid: type each line in its own box (Line 1, Line 2, Last line) in «Receipt layout», then try again",
    },    "print.logo_format_invalid": {
        "ar": "صورة اللوجو غير صحيحة: اختر صورة PNG أو JPG في «صورة اللوجو» في «شكل الإيصال»",
        "en": "Logo picture is not valid: choose a PNG or JPG picture in «Logo picture» in «Receipt layout»",
    },    "print.logo_too_large": {
        "ar": "صورة اللوجو كبيرة: الحد {limit} ك.ب. صغّرها ثم ارفعها من «صورة اللوجو» في «شكل الإيصال»",
        "en": "Logo picture is too large: the limit is {limit} KB. Shrink it, then upload it in «Logo picture» in «Receipt layout»",
    },    "print.logo_dimensions_too_big": {
        "ar": "أبعاد صورة اللوجو كبيرة جدًا: صغّرها ثم ارفعها من «صورة اللوجو» في «شكل الإيصال»",
        "en": "Logo picture dimensions are too big: shrink it, then upload it in «Logo picture» in «Receipt layout»",
    },    "print.logo_unreadable": {
        "ar": "تعذر قراءة صورة اللوجو: أعد حفظها صورة PNG أو JPG ثم ارفعها من «صورة اللوجو» في «شكل الإيصال»",
        "en": "Logo picture could not be read: save it again as a PNG or JPG picture, then upload it in «Logo picture» in «Receipt layout»",
    },    "print.logo_blank": {
        "ar": "صورة اللوجو فارغة (كلها بيضاء): اختر صورة فيها رسم ثم ارفعها من «صورة اللوجو» في «شكل الإيصال»",
        "en": "Logo picture is blank (all white): choose a picture that has a drawing in it, then upload it in «Logo picture» in «Receipt layout»",
    },})

MESSAGES.update({
    # ------------------------------------------------------------------ كشكول النواقص بالشكل الجديد
    "shortage_chat.off": {
        "ar": "كشكول النواقص بالشكل الجديد مغلق. يفتحه المالك من شاشة الكشكول أولًا، والشاشة القديمة تعمل كما هي",
        "en": "The new shortage book screen is closed. The owner opens it from the shortage book screen first; "
              "the old screen works as it is",
    },
    "shortage_chat.owner_only": {
        "ar": "فتح وإغلاق كشكول النواقص بالشكل الجديد للمالك فقط",
        "en": "Only the owner opens or closes the new shortage book screen",
    },
    "shortage_chat.switch_invalid": {
        "ar": "اختر فتح الشكل الجديد أو إغلاقه",
        "en": "Choose whether to open the new screen or close it",
    },
    "shortage_chat.reply_missing": {
        "ar": "الرسالة التي تردّ عليها غير موجودة في هذه الصيدلية",
        "en": "The message being answered is not in this pharmacy",
    },
    "shortage_chat.message_missing": {
        "ar": "الرسالة غير موجودة: حدّث الشاشة",
        "en": "Message not found: refresh the screen",
    },
    "shortage_chat.one_cursor": {
        "ar": "المؤشر واحد: إما قبل رسالة أو بعدها، لا الاثنان معًا",
        "en": "One cursor only: either before a message or after it, not both",
    },
    "shortage_chat.conversion_missing": {
        "ar": "هذا الصنف غير محوَّل من هذه الرسالة: حدّث الشاشة",
        "en": "That item was not converted from this message: refresh the screen",
    },
    "shortage_chat.converted_already": {
        "ar": "هذا الصنف محوَّل من هذه الرسالة بالفعل",
        "en": "That item is already converted from this message",
    },
    # والمفتاح مقفول: الشاشة القديمة رسالة واحدة = صنف واحد، فالرفض عن الرسالة لا عن الصنف — والرسالة تقول
    # السبب الحقيقي وتدل على الطريق (شاشة المحادثة) بدل أن تدّعي أن الصنف الثاني حُوِّل وهو لم يُحوَّل.
    "shortage_chat.message_converted": {
        "ar": "هذه الرسالة محوَّلة بالفعل إلى صنف واحد؛ افتح شاشة المحادثة لتحويل صنف آخر",
        "en": "This message is already converted to one item; open the conversation screen to convert another item",
    },
    "shortage_chat.mark_invalid": {
        "ar": "العلامة غير صحيحة: اختر مطلوب أو وصل أو إزالة العلامة",
        "en": "The mark is not valid: choose requested, arrived, or no mark",
    },
    "shortage_chat.mark_later": {
        "ar": "الحالتان «وصل جزئي» و«ملغي» تُكتبان مع دورة الطلب الكاملة، وليستا في هذه النسخة",
        "en": "The states partly arrived and cancelled come with the full order cycle; they are not in this version",
    },
    "shortage_chat.mark_step": {
        "ar": "لا يمكن تغيير العلامة من {current} إلى {next} في خطوة واحدة: أزل العلامة الحالية أولًا",
        "en": "The mark cannot change from {current} to {next} in one step: remove the current mark first",
    },
    "shortage_chat.mark_none": {
        "ar": "بدون علامة",
        "en": "no mark",
    },
    "shortage_chat.mark_requested": {
        "ar": "مطلوب",
        "en": "requested",
    },
    "shortage_chat.mark_arrived": {
        "ar": "وصل",
        "en": "arrived",
    },
    "shortage_chat.decision_invalid": {
        "ar": "اختر قبول الاقتراح أو رفضه",
        "en": "Choose to accept the suggestion or to reject it",
    },
    "shortage_chat.suggestion_missing": {
        "ar": "الاقتراح غير موجود أو حُسم بالفعل",
        "en": "The suggestion is not there, or it was already decided",
    },
    "shortage_chat.already_short": {
        "ar": "الصنف ناقص في القائمة بالفعل: ستُضاف ملاحظتك إلى ملاحظته",
        "en": "The item is already on the shortage list: your note is added to its note",
    },
    "shortage_chat.in_open_order": {
        "ar": "الصنف في طلبية لم تكتمل بعد: ستُضاف ملاحظتك إلى ملاحظته",
        "en": "The item is in an order that is not complete yet: your note is added to its note",
    },
})

MESSAGES.update({
    # ---------------------------------------- الشراء: كل رسائل فاتورة الشراء (863 review, 21/12)
    # The purchase screen's refusals lived in app/purchasing/service.py as Arabic literals, so the English
    # screen had no text for them and the gate in tests/test_rejection_messages.py could not see them.
    "purchase.file_missing": {
        "ar": "الملف غير موجود",
        "en": "The file was not found",
    },
    "purchase.file_original_missing": {
        "ar": "ملف الفاتورة الأصلي غير موجود على هذا الجهاز",
        "en": "The invoice's original file is not on this computer",
    },
    "purchase.file_empty": {
        "ar": "الملف فارغ",
        "en": "The file is empty",
    },
    "purchase.file_too_large": {
        "ar": "حجم الملف أكبر من المسموح",
        "en": "The file is larger than allowed",
    },
    "purchase.file_already_invoice": {
        "ar": "هذا الملف سُجّل من قبل كفاتورة",
        "en": "This file was already recorded as an invoice",
    },
    "purchase.file_not_invoice": {
        "ar": "هذا الملف ليس فاتورة يقرؤها البرنامج: لا يوجد فيه صنف ولا اسم مورد ولا رقم فاتورة. اختر ملف الفاتورة، أو"
              " أدخل الفاتورة يدويًا",
        "en": "This file is not an invoice the program can read: it has no item, no supplier's name and no invoice number."
              " Choose the invoice's file, or enter the invoice by hand",
    },
    "purchase.file_not_table": {
        "ar": "لا يمكن قراءة هذا الملف: محتواه ليس جدولًا. اختر ملف Excel (.xlsx) أو CSV",
        "en": "This file cannot be read: what is in it is not a table. Choose an Excel (.xlsx) or CSV file",
    },
    "purchase.branch_missing": {
        "ar": "لا يوجد فرع محدد للمستخدم",
        "en": "The user has no branch selected",
    },
    "purchase.invoice_number_duplicate": {
        "ar": "توجد فاتورة بالرقم نفسه من المورد نفسه مسجلة من قبل",
        "en": "An invoice with the same number from the same supplier is already recorded",
    },
    "purchase.supplier_missing": {
        "ar": "المورد غير موجود",
        "en": "The supplier was not found",
    },
    "purchase.invoice_total_over_ceiling": {
        "ar": "إجمالي الفاتورة أكبر من الحد المسموح",
        "en": "The invoice total is larger than the allowed limit",
    },
    "purchase.invoice_missing": {
        "ar": "الفاتورة غير موجودة",
        "en": "The invoice was not found",
    },
    "purchase.pay_supplier_first": {
        "ar": "حدد المورد قبل الدفع",
        "en": "Choose the supplier before paying",
    },
    "purchase.pay_reference_required": {
        "ar": "اكتب رقم التحويل أو العملية في «مرجع الدفع»",
        "en": "Enter the transfer or transaction number in «Payment reference»",
    },
    "purchase.date_invalid": {
        "ar": "التاريخ غير صحيح",
        "en": "The date is not valid",
    },
    "purchase.order_invalid": {
        "ar": "ترتيب غير صحيح",
        "en": "The order is not valid",
    },
    "purchase.invoice_not_draft": {
        "ar": "الفاتورة معتمدة أو ملغاة ولا يمكن تعديلها",
        "en": "The invoice is approved or cancelled and cannot be edited",
    },
    "purchase.stale_version_other_user": {
        "ar": "عُدّلت الفاتورة من مستخدم آخر، حدّث الصفحة",
        "en": "The invoice was edited by another user: refresh the page",
    },
    "purchase.value_negative": {
        "ar": "القيمة لا تكون بالسالب",
        "en": "A value cannot be negative",
    },
    "purchase.paid_amount_invalid": {
        "ar": "المبلغ المدفوع غير صحيح",
        "en": "The amount paid is not valid",
    },
    "purchase.paid_amount_negative": {
        "ar": "المبلغ المدفوع لا يكون بالسالب",
        "en": "The amount paid cannot be negative",
    },
    "purchase.payment_method_missing": {
        "ar": "اختر طريقة الدفع من القائمة",
        "en": "Choose the payment method from the list",
    },
    "purchase.invoice_date_invalid": {
        "ar": "تاريخ فاتورة المورد غير صحيح",
        "en": "The supplier invoice date is not valid",
    },
    "purchase.invoice_date_future": {
        "ar": "تاريخ فاتورة المورد بعد النهارده: مستحيل، راجع التاريخ",
        "en": "The supplier invoice date is after today: impossible, check the date",
    },
    "purchase.line_missing": {
        "ar": "السطر غير موجود",
        "en": "The line was not found",
    },
    "purchase.item_missing": {
        "ar": "الصنف غير موجود",
        "en": "The item was not found",
    },
    "purchase.expiry_unreadable": {
        "ar": "تاريخ صلاحية غير مفهوم (مثال: 05/2027)",
        "en": "The expiry date is not understood (for example 05/2027)",
    },
    "purchase.item_name_required": {
        "ar": "اسم الصنف مطلوب",
        "en": "The item name is required",
    },
    "purchase.line_total_over_ceiling": {
        "ar": "إجمالي السطر أكبر من الحد المسموح",
        "en": "The line total is larger than the allowed limit",
    },
    "purchase.qty_with_bonus_over_ceiling": {
        "ar": "الكمية مع البونص أكبر من الحد المسموح للصنف",
        "en": "The quantity with the bonus is larger than the limit allowed for the item",
    },
    "purchase.merge_qty_first": {
        "ar": "اكتب كمية السطرين الأول وبعدين ادمج",
        "en": "Enter both lines' quantities first, then merge",
    },
    "purchase.merge_fix_tax": {
        "ar": "صحّح ضريبة السطر وإجماليه قبل الدمج",
        "en": "Correct the line's tax and total before merging",
    },
    "purchase.merge_needs_review": {
        "ar": "في السطرين قيمة لم تُراجَع بعد؛ أكّدها أولًا ثم ادمج",
        "en": "A value on the two lines has not been reviewed yet: confirm it first, then merge",
    },
    "purchase.merge_not_identical": {
        "ar": "السطران غير متطابقين (الصنف والتشغيلة والصلاحية والسعر وهامش الموزع): لا يمكن دمجهما",
        "en": "The two lines are not identical (item, batch, expiry, price and the distributor's margin): they cannot be merged",
    },
    "purchase.merge_changes_total": {
        "ar": "السطران لن يُدمجا دون أن يتغير إجمالي الفاتورة؛ عدّل الكمية يدويًا",
        "en": "The two lines cannot be merged without changing the invoice total: edit the quantity by hand",
    },
    "purchase.qty_positive": {
        "ar": "الكمية لازم رقم صحيح أكبر من صفر",
        "en": "The quantity must be a whole number greater than zero",
    },
    "purchase.split_expiry_unreadable": {
        "ar": "الصلاحية غير مفهومة (مثال: 1128 أو 11/2028)",
        "en": "The expiry is not understood (for example 1128 or 11/2028)",
    },
    "purchase.split_same_expiry": {
        "ar": "هذه صلاحية السطر نفسها",
        "en": "This is the line's own expiry",
    },
    "purchase.split_fix_tax": {
        "ar": "صحّح ضريبة السطر وإجماليه قبل التقسيم",
        "en": "Correct the line's tax and total before splitting",
    },
    "purchase.split_changes_total": {
        "ar": "التقسيم كان هيغيّر إجمالي السطر؛ قسّمه يدويًا",
        "en": "The split would change the line total: split it by hand",
    },
    "purchase.discount_reading": {
        "ar": "الخصم في ملف المورد مكتوب بدون علامة %، ولا يوجد في الملف سعر صافٍ ولا إجمالي يوضح معناه. راجع ورقة المورد واختر الخصم الصحيح",
        "en": "The supplier's file writes the discount without a % sign, and it holds no net price or total that says what it means. Check the supplier's paper and choose the right discount",
    },
    "purchase.discount_reading_said": {
        "ar": "اخترت قراءة الخصم المكتوب في ملف المورد",
        "en": "You chose how the discount in the supplier's file is read",
    },
    "purchase.discount_reading_none": {
        "ar": "لا يوجد في سطور هذه الفاتورة خصم ينتظر اختيار قراءته",
        "en": "No line of this invoice has a discount that waits for its reading to be chosen",
    },
    "purchase.issue_not_overridable": {
        "ar": "هذا التنبيه لا يمكن تجاوزه",
        "en": "This warning cannot be overridden",
    },
    "purchase.issue_reason_required": {
        "ar": "اكتب سبب واضح لقبول الفرق",
        "en": "Write a clear reason for accepting the difference",
    },
    "purchase.issue_gone": {
        "ar": "هذا الفرق غير موجود الآن في الفاتورة",
        "en": "That difference is no longer on the invoice",
    },
    "purchase.stock_price_mode_missing": {
        "ar": "اختر طريقة تسعير الرصيد",
        "en": "Choose how the stock is priced",
    },
    "purchase.stock_price_review": {
        "ar": "راجع سعر الرصيد الحالي قبل الاعتماد",
        "en": "Review the current stock price before approving",
    },
    "purchase.invoice_date_future_approve": {
        "ar": "تاريخ فاتورة المورد بعد النهارده: مستحيل، صحّح التاريخ قبل الاعتماد",
        "en": "The supplier invoice date is after today: impossible, correct the date before approving",
    },
    "purchase.negative_amount": {
        "ar": "في الفاتورة قيمة بالسالب؛ لا يمكن اعتمادها",
        "en": "The invoice carries a negative amount and cannot be approved",
    },
    "purchase.negative_total": {
        "ar": "إجمالي الفاتورة بالسالب (الخصم الإضافي أكبر من إجمالي الأصناف)؛ لا يمكن اعتمادها",
        "en": "The invoice total is negative (the extra discount is larger than the lines' total) and it cannot be approved",
    },
    "purchase.price_changed": {
        "ar": "الرصيد أو السعر تغيّر. راجع الأسعار مرة أخرى قبل الاعتماد",
        "en": "The stock or the price changed: review the prices again before approving",
    },
    "purchase.cancel_reason_required": {
        "ar": "اكتب سبب إلغاء فاتورة الشراء",
        "en": "Write the reason for cancelling the purchase invoice",
    },
    "purchase.stale_version": {
        "ar": "عُدّلت الفاتورة، حدّث الصفحة",
        "en": "The invoice was edited: refresh the page",
    },
    "purchase.invoice_already_cancelled": {
        "ar": "الفاتورة ملغاة بالفعل",
        "en": "The invoice is already cancelled",
    },
    "purchase.stock_not_available": {
        "ar": "الكمية غير متاحة في المخزون (ربما بيعت)",
        "en": "That quantity is not available in stock (it may have sold)",
    },
    "purchase.paid_over_total": {
        "ar": "المدفوع ({paid} ج) أكبر من إجمالي الفاتورة ({total} ج): مستحيل، والدفعة المقدمة من شاشة دفع الموردين",
        "en": "The amount paid ({paid} EGP) is larger than the invoice total ({total} EGP): impossible, and the deposit is made from the suppliers' payment screen",
    },
    "purchase.paid_over_due": {
        "ar": "المورد عنده رصيد لنا؛ المستحق بعد هذه الفاتورة {due} ج فقط. اكتب المدفوع الآن بحد أقصى هذا المبلغ أو اختر آجل",
        "en": "The supplier has a balance owed to us; what this invoice leaves due is {due} EGP only. Enter the amount paid now at most this, or choose credit",
    },
    "purchase.fields_not_editable": {
        "ar": "حقول غير قابلة للتعديل: {fields}",
        "en": "Fields that cannot be edited: {fields}",
    },
    "purchase.tax_included_invalid": {
        "ar": "اختر إذا كانت ضريبة السطر مضافة أو مشمولة",
        "en": "Choose whether the line tax is added on top or included",
    },
    "purchase.value_invalid": {
        "ar": "قيمة غير صحيحة: {field}",
        "en": "A value is not valid: {field}",
    },
    "purchase.split_too_big": {
        "ar": "الكمية لازم أقل من كمية السطر ({qty})",
        "en": "The quantity must be less than the line's quantity ({qty})",
    },
})

MESSAGES.update({
    # ---------------------------------------- المرتجعات: نصوص الرفض التي كانت مكتوبة داخل الكود
    # The gate in tests/test_rejection_messages.py can only see a refusal that is a key, so the returns
    # screen's colloquial sentences became keys with their English half (21/12).
    "returns.invoice_not_found": {
        "ar": "لا توجد فاتورة شراء معتمدة بهذا الرقم لهذا المورد",
        "en": "No approved purchase invoice carries this number from this supplier",
    },
    "returns.hospital_lot": {
        "ar": "هذه التشغيلة من مخزن مستشفى الحكمة وليست من رصيد الصيدلية: مرتجع المورد يُعمل من رصيد الصيدلية فقط",
        "en": "This batch belongs to the Hikma hospital store, not to the pharmacy's own stock: a supplier return is made from the pharmacy's stock only",
    },
    "returns.whole_box_needed": {
        "ar": "«{name}» يُرجع للمورد بالعلبة الكاملة فقط (العلبة فيها {pack} وحدة): {qty} وحدة ليست علبًا كاملة. اكتب عدد العلب، وما لا يكمل علبة لا يُرجع للمورد",
        "en": "«{name}» goes back to the supplier in whole boxes only (a box holds {pack} units): {qty} units are not whole boxes. Enter a number of boxes; what does not fill a box cannot go back",
    },
    "returns.supplier_mismatch": {
        "ar": "لا توجد فاتورة شراء من هذا المورد للرصيد المختار؛ اختر المورد الذي سلّم الكمية",
        "en": "No purchase invoice from this supplier covers the chosen stock: choose the supplier who delivered it",
    },
    "returns.other_branch": {
        "ar": "هذه الفاتورة سُلّمت في فرع آخر؛ والمرتجع منها يُعمل من الفرع نفسه",
        "en": "This invoice was delivered to another branch; a return from it is made in that same branch",
    },
    "returns.box_units_mismatch": {
        "ar": "الكمية بالعلبة والوحدة غير متطابقتين",
        "en": "The quantity in boxes and in units do not agree",
    },
    "returns.line_not_in_invoice": {
        "ar": "السطر ليس من هذه الفاتورة",
        "en": "That line does not belong to this invoice",
    },
    "returns.whole_box_needed_plain": {
        "ar": "«{name}» يُرجع للمورد بالعلبة الكاملة فقط (العلبة فيها {pack} وحدة): اكتب عدد علب، وما لا يكمل علبة لا يُرجع للمورد",
        "en": "«{name}» goes back to the supplier in whole boxes only (a box holds {pack} units): enter a number of boxes; what does not fill a box cannot go back",
    },
    "returns.one_line_once": {
        "ar": "كل سطر من الفاتورة مرة واحدة فقط",
        "en": "Each line of the invoice goes back once only",
    },
    "returns.exceeds_line": {
        "ar": "«{name}»: الكمية أكبر من المتبقي من هذا السطر",
        "en": "«{name}»: the quantity is larger than what is left on this line",
    },
    "returns.insufficient_stock": {
        "ar": "«{name}»: الرصيد الموجود من هذه التشغيلة أقل من الكمية",
        "en": "«{name}»: the stock in this batch is less than the quantity",
    },
    "returns.bonus_line_whole": {
        "ar": "هذا السطر عليه بونص: يُرجع كله (المدفوع والبونص) — أو اكتب سبب المرتجع الجزئي",
        "en": "This line carries a bonus: it goes back whole (paid and bonus) — or write the reason for a partial return",
    },
    "returns.bonus_value_needed": {
        "ar": "«{name}»: اشتريته ومعه بونص؛ اكتب قيمة العلبة كما في إيصال المورد (صفر لو لم يحسبها)",
        "en": "“{name}” came with a bonus: write the value of a box as on the supplier's receipt (zero if he counted none)",
    },
    "returns.named_line_short": {
        "ar": "«{name}»: الباقي في الرصيد مما سُجّل {left} وحدة فقط والمطلوب {qty}؛ الرصيد نقص بعد تسجيله. ألغِ الطلب وصحّح السجل أولًا",
        "en": "“{name}”: only {left} units of what was registered are still in stock and {qty} are asked for: the stock went down since. Cancel the request and correct the register first",
    },
    "returns.lot_kept_for_supplier": {
        "ar": "«{name}» تشغيلة {lot} معزولة لمرتجع الشركة. سجّل استلام الشركة، أو أخرجها من سجل المنتهي أولًا",
        "en": "“{name}”, lot {lot}, is set aside for the supplier. Record what the supplier took, or take it out of the expired register first",
    },
    "returns.exceeds_bought": {
        "ar": "عدد العلب أكبر مما اشتريته من هذا المورد؛ المتبقي {left_boxes} علبة ({left_units} وحدة)",
        "en": "The number of boxes is larger than what you bought from this supplier; {left_boxes} boxes ({left_units} units) remain",
    },
    "returns.zero_value_reason": {
        "ar": "«{name}»: قيمة المرتجع المكتوبة صفر، وهذه الكمية مشتراة بـ {amount} ج. اكتب سبب إرجاعها بلا قيمة، أو ارجع واكتب القيمة",
        "en": "“{name}”: the value typed for the return is zero, and this quantity was bought for {amount} EGP. Write why it goes back for nothing, or go back and type the value",
    },
    "returns.value_needed": {
        "ar": "«{name}»: ليس له تكلفة مسجلة. اكتب قيمة العلبة الواحدة في هذا المرتجع بالجنيه (0 إذا كان يرجع بلا قيمة)",
        "en": "“{name}”: it has no recorded cost. Type the value of one box in this return, in EGP (0 if it goes back for nothing)",
    },
    "payroll.advance_far_month": {
        "ar": "شهر السلفة بعيد: اختر شهرًا من آخر ثلاثة شهور إلى سنة قادمة",
        "en": "The month of the advance is far off: choose one between three months ago and a year from now",
    },
    "payroll.far_month": {
        "ar": "شهر الراتب بعيد: اختر شهرًا من آخر سنة إلى سنة قادمة",
        "en": "The month of the salary is far off: choose one between a year ago and a year from now",
    },
    "payroll.net_below_zero": {
        "ar": "صافي الراتب أقل من صفر بمبلغ {short} ج، فلا يُعتمد ولا يُصرف. راجع أيام الحضور والخصم. وإن كانت السلف أكبر من الراتب: زِد «مكافأة» هذا الشهر بهذا المبلغ ليصبح الصافي صفرًا، وزِد «خصم» الشهر التالي بمثله",
        "en": "The net salary is {short} EGP below zero, so it is not approved and not paid. Check the days present and the deduction. If the advances are larger than the salary: raise this month's bonus by this amount so that the net becomes zero, and next month's deduction by the same",
    },
    "payroll.advance_twice": {
        "ar": "سُجّلت لهذا الموظف سلفة بالمبلغ نفسه ({amount} ج) قبل ثوانٍ. راجع «سلف الشهر» قبل أن تسجلها مرة أخرى",
        "en": "An advance of the same amount ({amount} EGP) was recorded for this employee seconds ago. Look at the month's advances before recording it again",
    },
    "expenses.day_future": {
        "ar": "تاريخ المصروف بعد اليوم: راجع التاريخ. وما لم يُدفع بعد يُسجَّل يوم دفعه",
        "en": "The date of the expense is after today: check the date. What has not been paid yet is recorded on the day it is paid",
    },
    "expenses.schedule_far_start": {
        "ar": "أول شهر بعيد: اختر شهرًا من آخر سنة إلى سنة قادمة",
        "en": "The first month is far off: choose one between a year ago and a year from now",
    },
    "expenses.schedule_far_month": {
        "ar": "الشهر بعيد: يمكن دفع المصروف المجدول لسنة قادمة على الأكثر",
        "en": "The month is far off: a scheduled expense can be paid at most a year ahead",
    },
    "returns.reason_required": {
        "ar": "{what} ولا توجد فاتورة شراء له: اكتب السبب في الملاحظة",
        "en": "{what} and it has no purchase invoice: write the reason in the note",
    },
})

MESSAGES.update({
    # ------------------------------------------------------- شبكة الصيدلية على HTTPS (tls)
    "net.tls_root_unreadable": {
        "ar": "ملف شهادة الجذر تالف ({file}): أعده من نسخة احتياطية، أو احذف فولدر tls وابدأ من جديد، ثم ركّب الشهادة على الهواتف مرة أخرى",
        "en": "The root certificate file is damaged ({file}): restore it from a backup, or delete the tls folder to start again and install the certificate on the phones again",
    },
    "net.tls_root_incomplete": {
        "ar": "شهادة الجذر ناقصة: يوجد ملف واحد فقط من root-ca.crt و root-ca.key. أعد الملفين من نسخة احتياطية، أو احذف فولدر tls وابدأ من جديد، ثم ركّب الشهادة على الهواتف مرة أخرى",
        "en": "The root certificate is incomplete: only one of root-ca.crt and root-ca.key is there. Restore both from a backup, or delete the tls folder to start again and install the certificate on the phones again",
    },
    "net.tls_root_not_ca": {
        "ar": "ملف root-ca.crt ليس شهادة جهة إصدار: احذف فولدر tls وابدأ من جديد، ثم ركّب الشهادة على الهواتف مرة أخرى",
        "en": "root-ca.crt is not a certificate authority: delete the tls folder to start again and install the certificate on the phones again",
    },
    "net.tls_root_expired": {
        "ar": "شهادة الجذر انتهت صلاحيتها: احذف فولدر tls وابدأ من جديد، ثم ركّب الشهادة على الهواتف مرة أخرى",
        "en": "The root certificate has expired: delete the tls folder to start again and install the certificate on the phones again",
    },
    "net.tls_key_unreadable": {
        "ar": "ملف مفتاح الشهادة تالف ({file}): احذف الشهادة والمفتاح من فولدر tls وأعد تشغيل البرنامج، وهو يعملهما مرة أخرى من نفس شهادة الجذر",
        "en": "The certificate key file is damaged ({file}): delete the certificate and its key from the tls folder and restart the program, which makes them again from the same root",
    },
    "net.tls_server_unreadable": {
        "ar": "ملف شهادة الجهاز تالف ({file}): احذف server.crt و server.key من فولدر tls وأعد تشغيل البرنامج، وهو يعملهما مرة أخرى من نفس شهادة الجذر",
        "en": "The server certificate file is damaged ({file}): delete server.crt and server.key from the tls folder and restart the program, which makes them again from the same root",
    },
    "net.tls_server_incomplete": {
        "ar": "شهادة الجهاز ناقصة: يوجد ملف واحد فقط من server.crt و server.key. احذف الاثنين من فولدر tls وأعد تشغيل البرنامج",
        "en": "The server certificate is incomplete: only one of server.crt and server.key is there. Delete both from the tls folder and restart the program",
    },
    "net.tls_server_key_mismatch": {
        "ar": "مفتاح شهادة الجهاز لا يطابقها: احذف server.crt و server.key من فولدر tls وأعد تشغيل البرنامج",
        "en": "The server key does not match the server certificate: delete server.crt and server.key from the tls folder and restart the program",
    },
    "net.tls_server_foreign": {
        "ar": "شهادة الجهاز ليست موقّعة من شهادة الجذر الخاصة بنا: احذف server.crt و server.key من فولدر tls وأعد تشغيل البرنامج",
        "en": "The server certificate is not signed by our own root certificate: delete server.crt and server.key from the tls folder and restart the program",
    },
    "net.tls_listener_failed": {
        "ar": "مستمع HTTPS لم يعمل على البورت {port} (البورت مشغول أو الشهادة مرفوضة): شبكة الصيدلية غير مفتوحة، والجهاز يعمل عادي",
        "en": "The HTTPS listener did not start on port {port} (the port is taken or the certificate was refused): the shop network is not open, and this device works normally",
    },
    "net.tls_address_not_local": {
        "ar": "العنوان أو الاسم {address} ليس على شبكة الصيدلية المحلية، وشهادة الصيدلية مسموح لها بشبكة الصيدلية فقط (عناوين الشبكة المحلية، وlocalhost، والأسماء المنتهية بـ .local): وصّل الجهاز على شبكة محلية، أو أوقف HTTPS للهواتف وارجع إلى http",
        "en": "The address or name {address} is not on the shop's local network, and the pharmacy certificate may only sign for it (local network addresses, localhost, and names ending in .local): put the PC on a local network, or turn HTTPS for phones off and go back to plain http",
    },
    "net.windows_this_pc_only": {
        "ar": "سؤال ويندوز يظهر على شاشة الكمبيوتر نفسه: افتح هذه الشاشة من كمبيوتر الصيدلية واضغط الزر هناك.",
        "en": "Windows asks on the PC's own screen: open this page on the pharmacy's PC and press the button there.",
    },
    "net.turn_on_first": {
        "ar": "شغّل الهاتف على شبكة الصيدلية أولًا (الخطوة 1)، ثم اسمح له من ويندوز.",
        "en": "Turn the shop network on first (step 1), then let Windows allow it.",
    },
    "net.tls_ca_missing": {
        "ar": "شهادة الجذر غير موجودة على هذا الجهاز: شغّل HTTPS للهواتف أولًا من شاشة الشبكة",
        "en": "The root certificate is not on this PC: turn on HTTPS for phones on the network screen first",
    },
})

MESSAGES.update({
    # ------------------------------------------------------------------ الليستة والمقارنة
    "suplist.switched_off": {
        "ar": "شاشة «الليستة والمقارنة» مغلقة: يفتحها المالك من الشاشة نفسها",
        "en": "The «Lists and comparison» screen is off: the owner turns it on from the screen itself",
    },
    "suplist.switch_owner_only": {
        "ar": "تشغيل «الليستة والمقارنة» وإيقافها للمالك فقط",
        "en": "Only the owner turns «Lists and comparison» on or off",
    },
    "suplist.switch_invalid": {
        "ar": "اختر تشغيل الشاشة أو إيقافها",
        "en": "Choose to turn the screen on or off",
    },
    "suplist.supplier_missing": {
        "ar": "اختر المورد صاحب الليستة من القائمة",
        "en": "Choose the supplier this list belongs to",
    },
    "suplist.supplier_stopped": {
        "ar": "المورد موقوف: شغّله من «الموردون وحساباتهم» قبل حفظ ليستته",
        "en": "This supplier is stopped: turn it on in Suppliers before saving its list",
    },
    "suplist.list_missing": {
        "ar": "الليستة غير موجودة أو حلّت محلها ليستة أحدث: حدّث الشاشة",
        "en": "The list is not there, or a newer one replaced it: refresh the screen",
    },
    "suplist.line_missing": {
        "ar": "سطر الليستة غير موجود: حدّث الشاشة",
        "en": "The list line is not there: refresh the screen",
    },
    "suplist.file_empty": {
        "ar": "الملف فارغ: اختر ملف الليستة الذي أرسله المورد",
        "en": "The file is empty: choose the list file the supplier sent",
    },
    "suplist.file_kind": {
        "ar": "الليستة تُقرأ من ملف Excel (.xlsx) أو CSV فقط: اطلبها من المورد بهذه الصيغة",
        "en": "A list is read from an Excel (.xlsx) or CSV file only: ask the supplier for one of these",
    },
    "suplist.sheet_missing": {
        "ar": "الورقة المختارة غير موجودة في الملف: اختر ورقة من القائمة",
        "en": "The chosen sheet is not in the file: choose one from the list",
    },
    "suplist.too_many_rows": {
        "ar": "الليستة أكبر من {limit} سطر: قسّم الملف",
        "en": "The list has more than {limit} lines: split the file",
    },
    "suplist.columns_invalid": {
        "ar": "اختيار الأعمدة غير صحيح: كل نوع يُختار لعمود واحد فقط",
        "en": "The column choice is not valid: each kind goes to one column only",
    },
    "suplist.columns_needed": {
        "ar": "حدّد عمود اسم الصنف، وعمود الخصم أو السعر بعد الخصم",
        "en": "Choose the item name column, and the discount or the price after discount column",
    },
    "suplist.no_lines": {
        "ar": "لا يوجد في الملف سطر فيه صنف وخصم أو سعر: راجع اختيار الأعمدة",
        "en": "No line in the file has an item with a discount or a price: check the columns",
    },
    "suplist.date_invalid": {
        "ar": "اكتب تاريخ الليستة",
        "en": "Enter the date of the list",
    },
    "suplist.date_future": {
        "ar": "تاريخ الليستة لا يكون بعد اليوم",
        "en": "The date of the list cannot be after today",
    },
    "suplist.newer_exists": {
        "ar": "توجد ليستة أحدث لهذا المورد بتاريخ {date}: لا تحل ليستة أقدم محلها",
        "en": "This supplier has a newer list dated {date}: an older one does not replace it",
    },
    "suplist.state_invalid": {
        "ar": "اختر نوع السطور من القائمة",
        "en": "Choose which lines to show from the list",
    },
    "suplist.pick_item": {
        "ar": "اختر الصنف، أو اضغط «ليس عندنا»",
        "en": "Choose the item, or press «Not ours»",
    },
    "suplist.compare_invalid": {
        "ar": "اختيارات المقارنة غير صحيحة: اخترها من القوائم",
        "en": "The comparison choices are not valid: choose them from the lists",
    },
})

MESSAGES.update({
    # ------------------------------------------------------------------ عرض التصريف
    "clearance.choice_invalid": {
        "ar": "اختر المدة من القائمة",
        "en": "Choose the period from the list",
    },
    "clearance.item_no_stock": {
        "ar": "لا توجد علبة كاملة صالحة للعرض من هذا الصنف",
        "en": "There is no whole box of this item that can be offered",
    },
    "clearance.lines_invalid": {
        "ar": "اختر أصناف العرض: من سطر إلى {limit} سطر",
        "en": "Choose the items of the offer: 1 to {limit} lines",
    },
    "clearance.line_invalid": {
        "ar": "راجع سطور العرض: الكمية علب كاملة، والخصم من صفر إلى أقل من 100%",
        "en": "Check the offer lines: whole boxes, and a discount from zero to under 100%",
    },
    "clearance.not_enough": {
        "ar": "المتاح للعرض من «{name}» بهذه الصلاحية {packs} علبة: قلّل الكمية أو حدّث الشاشة",
        "en": "«{name}» with this expiry has {packs} boxes to offer: reduce the quantity or refresh the screen",
    },
    "clearance.no_price": {
        "ar": "«{name}» بدون سعر جمهور: اكتب سعره في بطاقة الصنف أولًا",
        "en": "«{name}» has no public price: enter it in the item card first",
    },
})

MESSAGES.update({
    # ------------------------------------------------------------------ قاعدة العلبة الكاملة في الطلبية
    "keepbox.owner_only": {
        "ar": "تشغيل قاعدة العلبة الكاملة وإيقافها للمالك فقط",
        "en": "Only the owner turns the whole-box rule on or off",
    },
    "keepbox.choice_invalid": {
        "ar": "اختر تشغيل قاعدة العلبة الكاملة أو إيقافها",
        "en": "Choose to turn the whole-box rule on or off",
    },
    "keepbox.reason": {
        "ar": "لا توجد علبة كاملة على الرف (الباقي {qty} وحدة): علبة لمن يطلب علبة",
        "en": "No whole box on the shelf ({qty} units left): one box for whoever asks for a box",
    },
})

MESSAGES.update({
    # ------------------------------------------------------------------ رسائل ومهام بين الموظفين
    "staff_msg.missing": {
        "ar": "الرسالة أو المهمة غير موجودة: حدّث الشاشة",
        "en": "Message or task not found: refresh the screen",
    },
    "staff_msg.empty": {
        "ar": "اكتب الرسالة أولًا",
        "en": "Write the message first",
    },
    "staff_msg.too_long": {
        "ar": "الرسالة أطول من {max} حرف: قسّمها على رسالتين",
        "en": "The message is longer than {max} characters: split it into two",
    },
    "staff_msg.kind_invalid": {
        "ar": "اختر رسالة أو مهمة",
        "en": "Choose a message or a task",
    },
    "staff_msg.due_needs_task": {
        "ar": "اليوم المطلوب للمهام فقط: اختر «مهمة» أو امسح اليوم",
        "en": "A day is for tasks only: choose «Task» or clear the day",
    },
    "staff_msg.due_invalid": {
        "ar": "اليوم المطلوب غير صحيح",
        "en": "The day asked for is not valid",
    },
    "staff_msg.due_past": {
        "ar": "اليوم المطلوب مضى: اختر اليوم أو يومًا بعده",
        "en": "The day asked for has passed: choose today or a later day",
    },
    "staff_msg.due_far": {
        "ar": "اليوم المطلوب بعيد جدًا: آخره سنة من اليوم",
        "en": "The day asked for is too far: a year from today at most",
    },
    "staff_msg.to_self": {
        "ar": "اختر شخصًا غيرك",
        "en": "Choose someone other than yourself",
    },
    "staff_msg.person_missing": {
        "ar": "هذا الشخص غير موجود في الصيدلية أو حسابه موقوف",
        "en": "This person is not in the pharmacy, or his account is stopped",
    },
    "staff_msg.reply_missing": {
        "ar": "الرسالة التي تردّ عليها ليست في هذه المحادثة",
        "en": "The message being answered is not in this conversation",
    },
    "staff_msg.state_invalid": {
        "ar": "حالة المهمة غير صحيحة",
        "en": "The task state is not valid",
    },
    "staff_msg.not_a_task": {
        "ar": "هذه رسالة وليست مهمة",
        "en": "This is a message, not a task",
    },
    "staff_msg.cancel_writer_only": {
        "ar": "إلغاء المهمة لمن كتبها فقط",
        "en": "Only the person who wrote the task can call it off",
    },
    "staff_msg.done_receiver_only": {
        "ar": "من وصلته المهمة هو الذي ينهيها بزر «تمّت»",
        "en": "Only the person the task was given to can mark it done",
    },
    "staff_msg.closed_already": {
        "ar": "المهمة أُغلقت بالفعل: حدّث الشاشة",
        "en": "The task is already closed: refresh the screen",
    },
})

MESSAGES.update({
    # ------------------------------------------------------------------ أصناف خلصت ووقف بيعها (الطلبية)
    "soldout.owner_only": {
        "ar": "تشغيل قائمة «أصناف خلصت ووقف بيعها» وإيقافها للمالك فقط",
        "en": "Only the owner turns the «Ran out and stopped selling» list on or off",
    },
    "soldout.choice_invalid": {
        "ar": "اختر تشغيل قائمة «أصناف خلصت ووقف بيعها» أو إيقافها",
        "en": "Choose to turn the «Ran out and stopped selling» list on or off",
    },
    "soldout.this_month": {
        "ar": "بيع منه هذا الشهر {qty} وحدة",
        "en": "Sold {qty} units this month",
    },
    "soldout.months": {
        "ar": "بيع في {months} من آخر 12 شهرًا",
        "en": "Sold in {months} of the last 12 months",
    },
    "soldout.average": {
        "ar": "متوسط الشهر {avg} علبة، من الشهور التي كان فيها على الرف ({months})",
        "en": "Monthly average {avg} boxes, from the months it was on the shelf ({months})",
    },
    "soldout.plan_average": {
        "ar": "متوسط الشهر {avg} علبة، من آخر الشهور كما في الطلبية",
        "en": "Monthly average {avg} boxes, from the last months as in the order",
    },
    "soldout.no_average": {
        "ar": "لا يوجد متوسط من الشهور السابقة: الاقتراح علبة واحدة",
        "en": "No average from the months before: one box is suggested",
    },
})
