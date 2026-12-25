"""Which section an item belongs to, read from its name: what the words say, and whether they leave a doubt.

`judge` answers with a KIND (a shelf, not a section's name: suggest_sections.py knows what the pharmacy calls it), and
`sure`: True only when the words name one shelf and nothing in them points to another. What is not sure is a person's to
decide, with the most probable shelf first. Written for the way Egyptian pharmacies write a name: «سيبرو 500مجم 10 قرص»,
«30قراص», «قطره للعيون», «#ثلاجة», «24/TAB», «5 AMP». A syringe is not an injection, an insulin syringe is not insulin,
«4شرايط» are the strips of a box of tablets, «نقط» alone is never guessed (the mouth or the nose), «قطرة» is the eye's."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from .normalize import normalize_text


class Judged(NamedTuple):
    kind: str | None            # the most probable shelf
    sure: bool
    others: tuple[str, ...]     # the next ones, best first
    word: str                   # the word that says it (for the person who asks why)


def _w(text: str) -> frozenset[str]:
    return frozenset(normalize_text(t) for t in text.split())


# ------------------------------------------------------------------ the words of each shelf (one word each, both languages)
FRIDGE = _w("ثلاجة ثلاجه التلاجة تلاجة تلاجه fridge refrigerated")
# kept cold until the box is opened, whatever its form: insulins, the weekly weight and sugar pens, vaccines, sera
COLD = _w("انسولين أنسولين insulin انسوليناجيبت انسولينجيبت insulinagypt لانتوس لنتوس lantus ليفيمير levemir توجيو توجو toujeo ميكستارد مكستارد mixtard انسولاتارد insulatard"
          " اكترابيد actrapid نوفورابيد novorapid نوفوميكس novomix هيومالوج humalog هيومولين humulin ابيدرا ايبيدرا ايبدرا apidra تريسيبا tresiba رايزوديج ryzodeg"
          " اوزمبيك اوزيمبيك ozempic فيكتوزا victoza تروليسيتي تروليستي trulicity ساكسيندا saxenda مونجارو mounjaro ويجوفي wegovy"
          " فاكسين تطعيم لقاح vaccine vacc erythropoietin epoetin ابريكس eprex ريكورمون recormon نيوبوجين neupogen هيوميرا humira")
# the active ingredient written on the card says it when the trade name is unknown here: insulins, the weekly weight and sugar injections and
# the biologics as the pharmacist's reference has them (ST01, ST02; ST10: most of them, so those are asked for), and vaccines
COLD_INGREDIENT = _w("insulin انسولين semaglutide liraglutide dulaglutide tirzepatide exenatide lixisenatide vaccine فاكسين لقاح تطعيم")
OFTEN_COLD = _w("adalimumab etanercept infliximab golimumab certolizumab ustekinumab secukinumab ixekizumab risankizumab guselkumab dupilumab omalizumab mepolizumab benralizumab tezepelumab"
                " tocilizumab abatacept rituximab denosumab evolocumab alirocumab inclisiran erenumab galcanezumab fremanezumab eptinezumab interferon glatiramer natalizumab ocrelizumab ofatumumab"
                " emicizumab teriparatide")
INSULIN = _w("انسولين أنسولين insulin")
SYRINGE = _w("سرنجة سرنجه سرنجات سرنج syringe syringes syring")
FILLED = _w("معبأة معبأه معباه معبا prefilled pfs للحقن")
INJECTION = _w("امبول أمبول امبولة امبوله امبولات أمبولات امبولا فيال فيالات حقن حقنة حقنه خرطوش خرطوشة خراطيش خراطيس كارتريدج amp amps ampoule ampoules ampule ampules"
               "  فايل vial vials inj injection injections cartridge cartridges penfill penfills penfil infusion")
PEN = _w("قلم اقلام أقلام pen pens")
VEIN = _w("وريد وريدي بالوريد عضل عضلي بالعضل iv im")
# written «امبول» and breathed or drunk
NOT_INJECTED = {**{normalize_text(w): "inhal" for w in "بلموكورت بولميكورت pulmicort لنجوكورت lungocort فاركولين farcolin farcoline اتروفنت atrovent فينتولين ventolin بلميكورت".split()},
                **{normalize_text(w): "medicine" for w in "انتروجرمينا انتيروجرمينا enterogermina اومنيفورا omnevora".split()}}
SOLID = _w("قرص أقراص اقراص قراص قراس اقرص كبسول كبسولة كبسوله كبسولات كبسولا كسولة كسوله tab tabs tablet tablets tb cap caps capsule capsules softgel softgels caplet caplets"
           " lozenge lozenges lozeng lozenz فيلم افلام film films استحلاب مضغ للمضغ chewable chew odt حباية حبة حبوب")
STRIP = _w("شريط شرائط شرايط شريحة strip strips")
LIQUID = _w("شراب شرب syrup syrups syr syrp سيرب معلق suspension susp elixir اكسير linctus")
EYE_DROPS = _w("قطرة قطره قطرات")
DROPS = _w("نقط نقاط نقطة drop drops")
RUBBED = _w("مساج massage جل جيل gel")
SKIN = _w("كريم مرهم جل جيل لوشن لوسيون ايملجل فازلين رغوة رغوه دهان vaseline foam cream crm creme ointment oint gel emulgel emulsion lotion")
SUPP = _w("لبوس لبوسة لبوسه لبوسات اقماع أقماع قمع تحاميل تحميلة supp supps suppository suppositories ovule ovules pessary pessaries")
VAGINAL = _w("مهبلي مهبلى مهبلية مهبل vaginal vag")
RECTAL = _w("شرجي شرجية شرجيه rectal enema")
FIZZ = _w("فوار فوارة فوّار eff effervescent")
SACHET = _w("كيس أكياس اكياس اكيس ظرف أظرف فلتر sachet sachets sach sac sacs حبيبات granules")
BREATH = _w("بخاخ بخاخة بخاخه البخاخ سبراي اسبراي استنشاق للاستنشاق انهيلر انهالير انهيلير ايفوهيلر ديسكس تربوهيلر تيربوهيلر رذاذ spray inhaler inhalation inhal nebules nebulizer diskus discus"
            " turbuhaler turbohaler evohaler hfa puff puffs rotacaps")
MILK = _w("لبن حليب البان ألبان milk formula سيريلاك cerelac بيبيلاك bebelac سيميلاك similac ابتاميل aptamil بيوميل biomil نوفالاك novalac بروسوبي prosobee ايزوميل isomil"
          " انفاميل enfamil انفالاك enfalac هيرو hipp هيب جيجوز guigoz نوتريلون nutrilon نستوجين nestogen ريري")
FEEDING = _w("انشور ensure جلوسيرنا glucerna بيدياشور بيدياشيور pediasure فورتيكير بيدياكير")
SUPPLIES = _w("شاش قطن بلاستر بلستر بلاستير لاصق رباط اربطة أربطة كانيولا كانيولات قسطرة قسطره جوانتي جوانتى جوانتيات قفاز قفازات كمامة كمامات ترمومتر مشرط جبيرة عكاز مشد دعامة قربة"
              " ابرة ابر ابره لانست لانسيت جهاز اجهزة سماعة نبيولايزر نيبولايزر اختبار مقص ملقط ضمادة ضمادات جبس"
              " gauze bandage bandages plaster cannula cannulas catheter glove gloves mask masks lancet lancets thermometer cotton needle needles crepe splint glucometer tourniquet")
CARE = _w("كيلوت سوفي sofy اولويز always كوتكس kotex مولفيكس molfix pampers ذكري الحلاقة شامبو شامبوهات صابون صابونة صابونه غسول بلسم معجون فرشة فرشه فرش حفاض حفاضة حفاضات حفاظة حفاظات بامبرز بامبو فوط فوطة مناديل منديل شفرة شفرات حلاقة جيليت كولونيا كوندوم مزلق"
          " شاور استحمام shampoo shampo conditioner soap wash cleanser deodorant deo toothpaste toothbrush mouthwash diaper diapers wipes razor condom condoms lubricant shower shaving cologne")
SWEAT = _w("مزيل")
BEAUTY = _w("بلوك اسكرين سكرين سيروم سيرم ميسيلار شفاه الشفاه ميكب ميكاب مكياج روج ماسكارا مسكرة تفتيح مبيض تجاعيد مانيكير مقشر سكراب تونر كحل sunblock sunscreen spf micellar lips serum makeup lipstick mascara foundation moisturizer moisturizing"
            " moisturising whitening whitner aging wrinkle wrinkles toner scrub eyeliner")
SOLD_BY_LOOK = _w("نيفيا nivea")        # one name on creams, sprays, soaps and sticks
VEIN_FLUID = _w("رينجر ringer دكستروز dextrose ملح saline بالكاب")
LENSES = _w("عدسات lenses lens")
SMELL = _w("عرق العرق رائحة")
HAIR = _w("شعر للشعر الشعر hair scalp")
BODY = _w("بشرة للبشرة البشرة وجه للوجه الوجه جسم للجسم الجسم مرطب ترطيب body face facial شمس الشمس للشمس sun")
GARGLE = _w("غرغرة غرغره مضمضة gargle")
LIQUID_BASE = _w("محلول solution sol")

ANTISEPTIC = _w("مطهر معقم كحول antiseptic disinfectant alcohol")
POWDER = _w("بودرة بودره powder")
TEA = _w("شاي شاى tea اعشاب أعشاب herbs فلتر سيكم ايزيس ستيفيا سويتال stevia sweetal")      # drunk or a sweetener: the shelf is his to say
WATCH = _w("سكر جلوكوز chek check اكيوتشيك gluco glucose test")
TOPICAL_PLACE = _w("اسنان الاسنان teeth dental")
# what is dropped in the mouth: vitamins, iron, colic
BY_MOUTH = _w("بالفم للفم فم oral فيتامين vitamin vita فيتا حديد iron سيميثيكون سايميثيكون simethicone مغص colic زنك zinc كالسيوم calcium اوميجا omega د3 d3 k2 ك2")
VOLUME, WEIGHT = _w("مل ملل مللي ml"), _w("جم جرام gm g gram")
BABY_THINGS = _w("رضاعة رضاعه ببرونة ببرونه تيتينة تيتينه لهاية لهايه سكاتة سكاته عضاضة شفاط نظارة نظاره توكة bottle nipple pacifier teether")
STRENGTH = _w("مجم ملجم مج ملجرام mg مكجم mcg ميكروجرام ميكروجم وحدة وحده iu unit units")
_BODY_PART = {"eye": re.compile(r"^و?(?:ال|لل|بال)?(?:عين|عيون|عينين)$|^(?:eye|eyes|ophthalmic|ophth|oph)$"),
              "nose": re.compile(r"^و?(?:ال|لل|بال)?(?:انف|انفي|انفيه)$|^(?:nasal|nose|intranasal)$"),
              "ear": re.compile(r"^و?(?:ال|لل|بال)?(?:اذن|اذان)$|^(?:ear|ears|otic)$")}
_SPLIT = re.compile(r"[\s/'.,×*()+\-]+")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")

# the form a card says of itself (items.dosage_form, normalize.FORM_GROUP), as a word of the name would
FORM_KIND = {"tab": "solid", "cap": "solid", "chew": "solid", "lozenge": "solid", "syrup": "liquid", "susp": "liquid", "eyedrops": "eye", "cream": "skin",
             "oint": "skin", "gel": "skin", "lotion": "skin", "supp": "supp", "eff": "eff", "sachet": "eff", "spray": "inhal", "inhaler": "inhal",
             "amp": "inj", "vial": "inj", "inj": "inj", "injection": "inj", "shampoo": "care"}
UNIT_KIND = {**{normalize_text(w): k for k, words in {"solid": "شريط قرص كبسولة كبسوله strip tablet capsule", "inj": "امبول أمبول فيال حقنة ampoule vial", "eff": "كيس sachet",
                                                       "supp": "لبوسة لبوسه قمع suppository"}.items() for w in words.split()}}


@lru_cache(maxsize=1 << 16)
def _tokens(name: str) -> tuple[str, ...]:
    return tuple(t for t in _SPLIT.split(normalize_text(name).replace("%", " % ")) if t)


def judge(name_en: str | None, name_ar: str | None = None, form: str | None = None, unit: str | None = None, ingredient: str | None = None) -> Judged:
    """The shelf that the names, the recorded form, the unit it is sold by and the active ingredient say. Both names are read as one."""
    toks = _tokens(name_en or "") + _tokens(name_ar or "")
    if form and form not in FORM_KIND:
        toks += _tokens(form)
        form = None
    made_of = [w for w in _tokens(ingredient or "") if w in COLD_INGREDIENT or w in OFTEN_COLD]
    return _judge(toks, form or "", normalize_text(unit) if unit else "", made_of[0] if made_of else "")


@lru_cache(maxsize=1 << 16)
def _judge(toks: tuple[str, ...], form: str, unit: str, cold: str) -> Judged:
    have = frozenset(toks)
    said: list[str] = []

    def any_of(*sets) -> bool:
        for s in sets:
            hit = have & s
            if hit:
                said.append(next(t for t in toks if t in hit))
                return True
        return False

    def out(kind, sure=True, *others) -> Judged:
        word = said[-1] if said else ""
        return Judged(kind, sure, tuple(dict.fromkeys(o for o in others if o != kind)), word)

    first = toks[0] if toks else ""
    strength = bool(have & STRENGTH)
    solid = bool(have & SOLID) or (bool(have & STRIP) and strength)
    place = next((p for p, rx in _BODY_PART.items() if any(rx.match(t) for t in toks)), None)
    injected = bool(have & INJECTION)
    vaginal = bool(have & VAGINAL)

    pairs = set(zip(toks, toks[1:]))
    if "ق" in have or any(a.isdigit() and int(a) >= 10 and b == "ك" and (b, "2") not in pairs for a, b in pairs):
        solid = True                                     # «20 ق», «20ك»; «د3+ك2» is a vitamin
    # 1. a syringe is a tool, unless a medicine is inside it; and so is the needle of a pen
    if first in {"سن", "سنون"} and have & (PEN | COLD):
        said.append(first)
        return out("supplies")
    if first in SYRINGE or (have & SYRINGE and not strength and not have & (FILLED | FRIDGE) and not injected and "ml" not in have):
        any_of(SYRINGE)
        return out("supplies")
    if have & SYRINGE and have & INSULIN and not have & FRIDGE:
        any_of(SYRINGE)
        return out("supplies")
    if first in SUPPLIES and not (solid and strength):
        any_of(SUPPLIES)
        return out("supplies")
    # 2. what is kept cold stands in the fridge, whatever its form
    if any_of(FRIDGE):
        return out("fridge")
    if have & COLD and not have & SUPPLIES:
        any_of(COLD)
        return out("fridge", not solid, "solid" if solid else "inj")
    if cold and not solid and form not in ("tab", "cap"):
        said.append(cold)
        return out("fridge", cold in COLD_INGREDIENT, "inj")
    # 3. the eye, the ear and the nose: their drops, ointments and sprays; not what is swallowed for them
    if place and not solid and not have & (FIZZ | SACHET):
        said.append(next(t for t in toks if _BODY_PART[place].match(t)))
        if have & BEAUTY or (place == "eye" and have & _w("cream كريم حول هالات") and not have & (DROPS | EYE_DROPS)):
            return out("beauty", False, "eye", "skin")
        if have & (SUPPLIES | CARE):
            return out("supplies" if have & SUPPLIES else "care", False, "eye")
        local = have & (EYE_DROPS | DROPS | SKIN | BREATH | LIQUID | LIQUID_BASE) or "ml" in have or "مل" in have or form in FORM_KIND
        return out("eye", bool(local), "medicine")
    if have & LENSES and any_of(LENSES):
        return out("eye", False, "care")
    if any_of(EYE_DROPS) and not solid:
        return out("eye", not have & (BY_MOUTH | TEA), "drops")
    # 4. swallowed
    if solid:
        any_of(SOLID, STRIP)
        if vaginal:
            return out("supp", False, "solid")
        if have & BREATH and any_of(BREATH):
            return out("inhal")
        if have & FIZZ and any_of(FIZZ):
            return out("eff")
        if injected:
            return out("solid", False, "inj")
        if have & SACHET:
            return out("solid", False, "eff")
        if not strength and have & (SUPPLIES | CARE) and any_of(SUPPLIES, CARE):
            return out("supplies" if have & SUPPLIES else "care", False, "solid")
        if have & (SKIN | LIQUID | SUPP):
            other = "skin" if have & SKIN else "liquid" if have & LIQUID else "supp"
            return out("solid", False, other)
        return out("solid")
    # 5. what only washes, feeds or adorns
    if first in {"نان", "nan"} and have & WEIGHT:
        said.append(first)
        return out("milk")
    if have & MILK and not have & (SKIN | CARE | SUPPLIES | DROPS | LIQUID | BREATH | SUPP) and any_of(MILK):
        return out("milk")
    if any_of(FEEDING):
        return out("milk", False, "medicine")
    if ("ماء", "غريب") in pairs:
        said.append("ماء غريب")
        return out("liquid")
    if have & CARE and any_of(CARE):
        if have & LIQUID:                                # «بلسم شراب» is a cough syrup
            return out("liquid", False, "care")
        if "%" in have or strength or have & (INJECTION | SUPP):
            return out("care", False, "skin", "medicine")
        if have & BEAUTY:
            return out("care", False, "beauty")
        return out("care")
    if ("رول", "اون") in pairs or ("roll", "on") in pairs:
        said.append("رول اون")
        return out("skin" if have & RUBBED else "care")   # «رول اون مساج جل» is rubbed on a sore back; a deodorant says neither word
    if any_of(SWEAT):
        return out("care", bool(have & SMELL) and not have & BEAUTY, "beauty")
    if have & SOLD_BY_LOOK and any_of(SOLD_BY_LOOK):
        return out("care", False, "beauty", "skin")
    if have & BEAUTY and any_of(BEAUTY):
        return out("beauty", not have & (HAIR | INJECTION | SUPPLIES), "care", "skin")
    if have & HAIR and any_of(HAIR):
        return out("care", not injected, "beauty", "inj" if injected else "skin")
    if have & SUPPLIES and any_of(SUPPLIES):
        return out("supplies", not (strength or injected or have & (SKIN | LIQUID | SUPP)), "medicine")
    if any_of(BABY_THINGS):
        return out("supplies", False, "care")
    if any_of(GARGLE):
        return out("care", False, "medicine")
    # 6. the other forms
    if injected or have & PEN or (have & SYRINGE) or have & FILLED:
        any_of(INJECTION, PEN, SYRINGE, FILLED)
        if have & _w("استنشاق للاستنشاق inhalation"):
            return out("inhal")
        for t in toks:
            if t in NOT_INJECTED:
                said.append(t)
                return out(NOT_INJECTED[t], False, "inj")
        if have & RECTAL:
            return out("supp", False, "medicine")
        if have & (BY_MOUTH - {"د3", "d3"}) or have & LIQUID:
            return out("inj", False, "liquid", "medicine")
        if have & BREATH:
            return out("inhal", False, "inj")
        if have & BODY:
            return out("inj", False, "beauty")
        return out("inj", not have & PEN or strength)
    if have & RECTAL and any_of(RECTAL):
        return out("supp", bool(have & SUPP), "medicine")
    if any_of(SUPP):
        return out("supp")
    if any_of(FIZZ):
        return out("eff")
    if have & SACHET and any_of(SACHET):
        if have & TEA:
            return out("eff", False, "medicine")
        return out("eff")
    if any_of(BREATH):
        return out("inhal", not have & BODY, "beauty" if have & BODY else "medicine")
    if have & _w("جرعة doses") and any(_NUMBER.fullmatch(t) and float(t) >= 30 for t in toks):
        said.append("جرعة")
        return out("inhal", False, "medicine")
    if have & DROPS and any_of(DROPS):
        if have & BY_MOUTH or pairs & {("د", "3"), ("دي", "3"), ("d", "3")}:
            return out("drops")
        return out(None if have & LIQUID else "drops", False, "drops", "eye")
    if any_of(LIQUID):
        return out("liquid", not have & SKIN, "skin")
    if any_of(SKIN):
        if have & TOPICAL_PLACE:
            return out("care", False, "skin")
        if have & BODY:
            return out("skin", False, "beauty", "care")
        return out("skin")
    # 7. nothing in the names: the card's own form, then the unit it is sold by
    if form in FORM_KIND:
        said.append(form)
        return out(FORM_KIND[form])
    if form == "drops":
        return out("drops", False, "eye")
    if any_of(ANTISEPTIC):
        return out("supplies", False, "medicine")
    if have & VEIN_FLUID and any_of(VEIN_FLUID):
        return out("inj", False, "medicine")
    if any_of(LIQUID_BASE):
        if have & VEIN:
            return out("inj")
        if "تنفسي" in have:
            return out("inhal")
        return out("skin", False, "medicine", "liquid")
    if any_of(POWDER):
        return out("skin", False, "care", "medicine")
    if any_of(STRIP):
        return out("supplies", False, "solid") if have & WATCH else out("solid", False, "supplies")
    if have & VEIN and any_of(VEIN):
        return out("inj", False, "medicine")
    if have & BODY and any_of(BODY):
        return out("beauty", False, "care")
    if unit in UNIT_KIND:
        said.append(unit)
        return out(UNIT_KIND[unit])
    volume, weight = have & VOLUME, have & WEIGHT
    if strength:
        any_of(STRENGTH)
        return out("liquid", False, "medicine", "inj") if volume else out("medicine", True, "solid")
    if volume:
        return Judged("liquid", False, ("medicine", "skin"), next(t for t in toks if t in volume))
    if weight:
        return Judged("skin", False, ("medicine", "milk"), next(t for t in toks if t in weight))
    return Judged(None, False, (), "")


# ------------------------------------------------------------------ a group of the old program, by its name
_GROUPS = [(kind, re.compile(words)) for kind, words in (
    ("fridge", r"ثلاج|تلاج|fridge|refriger"), ("inj", r"حقن|امبول|فيال|inject|ampoul"), ("beauty", r"تجميل|مكياج|ميكب|cosm|make ?up|beauty"),
    ("care", r"عنايه|شخصي|شامبو|صابون|personal|\bcare\b|hygien"), ("supplies", r"مستلزم|اكسسوار|اجهزه|suppl|accessor|device|disposabl"),
    ("milk", r"البان|لبن|حليب|اغذيه|milk|baby food"), ("eye", r"قطره|قطرات|عيون|\beye"), ("supp", r"لبوس|اقماع|suppos"), ("eff", r"فوار|اكياس|efferv|sachet"),
    ("liquid", r"شراب|معلق|syrup|suspens"), ("skin", r"كريم|مراهم|مرهم|cream|ointm|topical"), ("inhal", r"بخاخ|استنشاق|inhal|spray"),
    ("solid", r"اقراص|كبسول|tablet|capsul"))]


def group_kind(name: str | None) -> str | None:
    """The shelf a group's own name says («مستحضرات تجميل»), or None when it says none or more than one."""
    text = normalize_text(name)
    hits = [k for k, rx in _GROUPS if rx.search(text)]
    return hits[0] if len(hits) == 1 else None
