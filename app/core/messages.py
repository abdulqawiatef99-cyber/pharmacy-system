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
    "sale.line_not_found": {
        "ar": "السطر غير موجود في الفاتورة: حدّث الشاشة واختر الصنف من جديد",
        "en": "Line not found on the invoice: refresh the screen and pick the item again",
    },
    "sale.lines_unavailable": {
        "ar": "توجد أصناف غير متاحة أو بدون سعر: افتح السطر وحدّد الكمية أو السعر ثم أتمم البيع",
        "en": "Some items are unavailable or have no price: open the line, set the quantity or the price, then complete the sale",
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
    "sale.drawer_short": {
        "ar": "النقدية في الخزينة لا تكفي لإرجاع {owed} ج للعميل. حوّل المبلغ من الخزينة الرئيسية إلى الخزينة (الخزينة الرئيسية والحسابات ← تحويل بين الحسابات)، أو اطلبه من المدير، ثم ألغِ الفاتورة مرة أخرى.",
        "en": "The drawer does not hold enough cash to give {owed} EGP back to the customer. Move the amount from the main safe to the drawer (Main safe and accounts → Transfer between accounts), or ask the manager, then void the invoice again.",
    },
    "sale.drawer_short_balance": {
        "ar": "النقدية في الخزينة لا تكفي لإرجاع {owed} ج للعميل. حوّل المبلغ من الخزينة الرئيسية إلى الخزينة (الخزينة الرئيسية والحسابات ← تحويل بين الحسابات)، أو اطلبه من المدير، ثم ألغِ الفاتورة مرة أخرى. النقدية في الخزينة الآن {balance} ج.",
        "en": "The drawer does not hold enough cash to give {owed} EGP back to the customer. Move the amount from the main safe to the drawer (Main safe and accounts → Transfer between accounts), or ask the manager, then void the invoice again. The drawer now holds {balance} EGP.",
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
    "customer.phone_taken": {
        "ar": "رقم الهاتف مسجل لعميل آخر: ابحث عن العميل بالرقم وافتح صفحته",
        "en": "That phone number belongs to another customer: search for the customer by the number and open his page",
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
    "approval.mismatch": {
        "ar": "الموافقة لعملية مختلفة: أعد طلب الموافقة من العملية نفسها",
        "en": "The approval is for a different operation: request it again from the operation itself",
    },
    "approval.approver_invalid": {
        "ar": "صلاحية الموافق تغيّرت: أعد طلب الموافقة من العملية نفسها",
        "en": "The approver's permission changed: request the approval again from the operation itself",
    },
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
    "catalog.barcode_invalid": {
        "ar": "باركود غير صحيح: اكتب باركودًا من أرقام أو حروف إنجليزية",
        "en": "Barcode is not valid: type a barcode of digits or English letters",
    },
    "catalog.barcode_taken": {
        "ar": "الباركود مسجل على صنف آخر: افتح ذلك الصنف أو اكتب باركودًا مختلفًا",
        "en": "That barcode belongs to another item: open that item, or type a different barcode",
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


def msg(key: str, **values) -> str:
    """The Arabic text of `key`, with `{name}` placeholders filled from `values`.

    An unknown key returns the key itself: a typo shows up as `sale.some_key` on the screen instead of
    turning a refusal into a crash, so no refusal ever changes behaviour because of this module.
    """
    entry = MESSAGES.get(key)
    if entry is None:
        return key
    text = entry["ar"]
    return text.format(**values) if values else text


def translate(text) -> str | None:
    """The English of a text this module produced, or None when it did not produce it.

    The screen sends its language with each request, so a refusal is served in English to a cashier
    reading English: an exact match first, then the entry whose Arabic matches with its {values} filled.
    A value that is itself one of this module's texts is translated too, so a sentence does not carry
    half Arabic into the English screen (the delivery path inside {steps} is the case that found this).
    """
    if not isinstance(text, str):
        return None
    try:
        for entry in MESSAGES.values():
            if entry["ar"] == text:
                return entry["en"]
        for pattern, english in _templates():
            match = pattern.match(text)
            if match:
                values = {name: (translate(value) or value) for name, value in match.groupdict().items()}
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
    return text.format(**values) if values else text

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
    "backup.restore_warnings": {
        "ar": "هذه النسخة بها فرق رصيد في المخزون أو سجل مراجعة مكسور. الملف نفسه سليم والبيانات مقروءة، وستُرجع كما هي. راجع التحذيرات ثم أكّد الموافقة",
        "en": "This backup has a stock balance difference or a broken audit log. The file itself is sound and the data readable, and it will be restored as it is. Check the warnings, then confirm",
    },
})

MESSAGES.update({
    "catalog.invalid_data": {
        "ar": "بيانات الصنف غير صحيحة: {detail}. راجع الاسم والتركيز والعبوة ثم أعد الحفظ",
        "en": "The item data is not valid: {detail}. Check the name, strength and pack, then save again",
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
