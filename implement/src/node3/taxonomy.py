"""Sci2Env discipline taxonomy (8 domains, 50 fields), with a best-effort mapping to the
TB-Science domain/field taxonomy used by the ``tbsci`` export profile.

The slugs are the keys of Sci2Env's ``.github/reviewer-pool.yml`` (``reviewers_by_field``);
the Chinese names are the ones in the project's call for tasks. Sci2Env reads a task's
classification from its path, so these slugs *are* the interface: ``tasks/<domain>/<field>/<task>/``.
tests/test_taxonomy.py compares them with the reviewer pool when this folder sits in a Sci2Env checkout.

Paths: sci2env profile -> ``tasks/<domain>/<field>/<slug>/``;
       tbsci profile   -> ``tasks/<tb-domain>/<tb-field>/<slug>/``.
"""

from __future__ import annotations

PS, ES, LS, MS, EA = (
    "physical-sciences",
    "engineering-sciences",
    "life-sciences",
    "mathematical-sciences",
    "earth-sciences",
)

# domain slug -> (Chinese name, {field slug: (Chinese name, tb domain, tb field)})
TAXONOMY: dict[str, tuple[str, dict[str, tuple[str, str, str]]]] = {
    "mathematical-and-physical-sciences": ("数理", {
        "mathematics": ("数学", MS, "applied-mathematics"),
        "mechanics": ("力学", PS, "physics"),
        "astronomy": ("天文学", PS, "astronomy"),
        "physics": ("物理学", PS, "physics"),
    }),
    "chemical-sciences": ("化学", {
        "inorganic-chemistry": ("无机化学", PS, "chemistry"),
        "organic-chemistry": ("有机化学", PS, "chemistry"),
        "physical-and-analytical-chemistry": ("物理与分析化学", PS, "chemistry"),
        "polymer-science": ("高分子科学", PS, "chemistry"),
        "chemical-engineering": ("化学工程", ES, "chemical-engineering"),
        "chemical-biology": ("化学生物学", LS, "biology"),
    }),
    "life-sciences": ("生命", {
        "microbiology": ("微生物学", LS, "biology"),
        "botany": ("植物学", LS, "biology"),
        "zoology": ("动物学", LS, "biology"),
        "ecology": ("生态学", LS, "ecology"),
        "molecular-genetic-and-cell-biology": ("分子、遗传与细胞生物学", LS, "biology"),
        "immunology": ("免疫学", LS, "biology"),
        "neuroscience-and-integrative-physiology": ("神经与整合生理学", LS, "neuroscience"),
        "bioengineering-and-developmental-biology": ("生物工程与发育生物学", LS, "biology"),
        "agricultural-and-forestry-sciences": ("农业与林业科学", LS, "ecology"),
        "animal-veterinary-aquatic-and-food-sciences": ("畜牧、兽医、水产与食品科学", LS, "biology"),
    }),
    "earth-sciences": ("地球", {
        "geography": ("地理学", EA, "geosciences"),
        "geology-and-geochemistry": ("地质与地球化学", EA, "geosciences"),
        "geophysics-and-space-physics": ("地球物理与空间物理", EA, "geosciences"),
        "atmospheric-and-ocean-sciences": ("大气与海洋科学", EA, "atmospheric-sciences"),
    }),
    "engineering-sciences": ("工程", {
        "metallurgical-and-mining-engineering": ("冶金与矿业工程", ES, "mechanical-engineering"),
        "mechanical-engineering": ("机械工程", ES, "mechanical-engineering"),
        "energy-and-electrical-engineering": ("能源与电气工程", ES, "electrical-engineering"),
        "architectural-and-structural-engineering": ("建筑与结构工程", ES, "civil-engineering"),
        "hydraulic-and-ocean-engineering": ("水利与海洋工程", ES, "civil-engineering"),
    }),
    "materials-science": ("材料", {
        "metallic-materials": ("金属材料", PS, "materials-science"),
        "inorganic-nonmetallic-materials": ("无机非金属材料", PS, "materials-science"),
        "organic-polymer-materials": ("有机高分子材料", PS, "materials-science"),
    }),
    "information-sciences": ("信息", {
        "electronics-and-information-systems": ("电子学与信息系统", ES, "electrical-engineering"),
        "computer-science": ("计算机科学", MS, "applied-mathematics"),
        "automation": ("自动化", ES, "electrical-engineering"),
        "semiconductor-science-and-information-devices": ("半导体科学与信息器件", ES, "electrical-engineering"),
        "optics-and-optoelectronics": ("光学和光电子学", PS, "physics"),
    }),
    "medical-sciences": ("医学", {
        "respiratory-and-circulatory-medicine": ("呼吸与循环医学", LS, "medicine"),
        "digestive-urinary-and-metabolic-medicine": ("消化、泌尿与代谢医学", LS, "medicine"),
        "hematology-immunology-and-infectious-diseases": ("血液、免疫与感染医学", LS, "medicine"),
        "reproductive-and-perinatal-medicine": ("生殖与围生医学", LS, "medicine"),
        "sports-dermatological-and-geriatric-medicine": ("运动、皮肤与老年医学", LS, "medicine"),
        "neurology-and-psychiatry": ("神经与精神医学", LS, "neuroscience"),
        "ophthalmology-otorhinolaryngology-and-oral-medicine": ("眼耳鼻喉与口腔医学", LS, "medicine"),
        "emergency-critical-care-and-rehabilitation-medicine": ("急重症与康复医学", LS, "medicine"),
        "oncology": ("肿瘤学", LS, "medicine"),
        "medical-technology-and-special-medicine": ("医学技术与特种医学", LS, "medicine"),
        "preventive-endemic-and-occupational-medicine": ("预防、地方病与职业医学", LS, "medicine"),
        "traditional-chinese-and-integrative-medicine": ("中医药与中西医结合", LS, "medicine"),
        "pharmacy-and-pharmacology": ("药物学与药理学", LS, "medicine"),
    }),
}

TBSCI_FIELDS: dict[str, set[str]] = {
    EA: {"atmospheric-sciences", "environmental-sciences", "geosciences", "ocean-sciences"},
    ES: {"chemical-engineering", "civil-engineering", "electrical-engineering", "mechanical-engineering"},
    LS: {"biology", "ecology", "medicine", "neuroscience"},
    MS: {"applied-mathematics", "formal-mathematics", "operations-research", "statistics"},
    PS: {"astronomy", "chemistry", "materials-science", "physics"},
}


def resolve_domain(name: str) -> str:
    """Accept a domain slug or its Chinese name; return the slug."""
    name = name.strip()
    if name in TAXONOMY:
        return name
    for slug, (zh, _) in TAXONOMY.items():
        if name == zh:
            return slug
    raise ValueError(f"unknown domain {name!r}; expected one of {[*TAXONOMY]} or {[v[0] for v in TAXONOMY.values()]}")


def resolve_field(domain: str, name: str) -> str:
    dom = resolve_domain(domain)
    fields = TAXONOMY[dom][1]
    name = name.strip()
    if name in fields:
        return name
    for slug, (zh, _, _) in fields.items():
        if name == zh:
            return slug
    raise ValueError(f"unknown field {name!r} in domain {dom!r}; expected one of {[*fields]}")


def is_pair(domain: str, field: str) -> bool:
    return field in TAXONOMY.get(domain, ("", {}))[1]


def names_zh(domain: str, field: str) -> tuple[str, str]:
    dom_zh, fields = TAXONOMY[domain]
    return dom_zh, fields[field][0]


def tbsci_mapping(domain: str, field: str) -> tuple[str, str]:
    _, tb_domain, tb_field = TAXONOMY[domain][1][field]
    return tb_domain, tb_field


def is_tbsci_pair(domain: str, field: str) -> bool:
    return field in TBSCI_FIELDS.get(domain, set())
