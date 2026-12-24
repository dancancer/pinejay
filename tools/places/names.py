"""地名的更正。原始数据里有繁体写法、旧称和拼错的，生成时统一改过来。"""
import re
import unicodedata

TRADITIONAL = str.maketrans(
    "亞佈來倫傑儂兒內凱別劍勞區喬國圖夢奧孫實寧寬將專岡島峽崑庫廣彥徹恆愛憲懷戶揚曉會東棟楨極樂樓橋檳欽歐歷溫漢澤濟濱灘灣烏熱爾瑪環瓊當盧碼窩約納紐紹統綏綠維緬縣總羅義聖聯興舊茲華萊萬葉蓋薩藍蘇蘭蘿裏訥誇誕諫諾謝讓豐貝貢費賈賓賽贊車軍農連達邁邊鄧錫鎮長門開關陽雙霧靈韋順頓領馬魚魯鮑鮭鷹麗麥麼黃齊龍龐巿玆掦",
    "亚布来伦杰侬儿内凯别剑劳区乔国图梦奥孙实宁宽将专冈岛峡昆库广彦彻恒爱宪怀户扬晓会东栋桢极乐楼桥槟钦欧历温汉泽济滨滩湾乌热尔玛环琼当卢码窝约纳纽绍统绥绿维缅县总罗义圣联兴旧兹华莱万叶盖萨蓝苏兰萝里讷夸诞谏诺谢让丰贝贡费贾宾赛赞车军农连达迈边邓锡镇长门开关阳双雾灵韦顺顿领马鱼鲁鲍鲑鹰丽麦么黄齐龙庞市兹扬")

# 中国的城市，按 (省, 原来的英文) 找
CITIES = {
    ("天津市", "Hangu"): ("汉沽", "Hangu"), ("北京市", "Changping"): ("昌平", "Changping"), ("湖北省", "Jianmen"): ("天门", "Tianmen"),
    ("广西壮族自治区", "Bose"): ("百色", "Baise"), ("广西壮族自治区", "Yishan"): ("宜州", "Yizhou"), ("福建省", "Ninde"): ("宁德", "Ningde"),
    ("陕西省", "Dali"): ("大荔", "Dali"), ("甘肃省", "Anxi"): ("瓜州", "Guazhou"), ("辽宁省", "Jinxi"): ("葫芦岛", "Huludao"),
    ("内蒙古自治区", "Jining"): ("集宁", "Jining"), ("内蒙古自治区", "Bugt"): ("博克图", "Boketu"), ("内蒙古自治区", "Orongen Zizhiqi"): ("鄂伦春", "Oroqen"),
    ("内蒙古自治区", "Hailar"): ("海拉尔", "Hailar"), ("黑龙江省", "Nancha"): ("南岔", "Nancha"), ("云南省", "Tengchong"): ("腾冲", "Tengchong"),
    ("湖北省", "Puqi"): ("赤壁", "Chibi"), ("新疆维吾尔自治区", "Hami"): ("哈密", "Hami"), ("新疆维吾尔自治区", "Quiemo"): ("且末", "Qiemo"),
    ("青海省", "Jyekundo"): ("玉树", "Yushu"), ("西藏自治区", "Nagchu"): ("那曲", "Nagqu"), ("西藏自治区", "Gyangze"): ("江孜", "Gyangze"),
    ("安徽省", "Xuanzhou"): ("宣城", "Xuancheng"), ("广东省", "Lianxian"): ("连州", "Lianzhou"), ("江苏省", "Huaiyin"): ("淮安", "Huai'an"),
    ("湖北省", "Zicheng"): ("枝城", "Zhicheng"), ("湖北省", "Yunxian"): ("郧阳", "Yunyang"), ("新疆维吾尔自治区", "Kuqa"): ("库车", "Kuqa"),
}
# 中国城市的英文：拼错的，以及漏了隔音符号的
SPELLING = {
    "Buizhou": "Binzhou", "Xiangtai": "Xingtai", "Zhaotang": "Zhaotong", "Mudangiang": "Mudanjiang", "Shenyeng": "Shenyang", "Yingkow": "Yingkou",
    "Jiaojing": "Jiaojiang", "Xian": "Xi'an", "Jian": "Ji'an", "Taian": "Tai'an", "Luan": "Lu'an", "Yaan": "Ya'an", "Fuan": "Fu'an", "Daan": "Da'an",
    "Qingan": "Qing'an", "Nongan": "Nong'an", "Ningan": "Ning'an", "Yian": "Yi'an",
}
# 省一级和国外的，按原来的英文找
AREAS = {
    "Inner Mongol": ("内蒙古自治区", "Inner Mongolia"), "Northern Areas": ("吉尔吉特－巴尔蒂斯坦", "Gilgit-Baltistan"),
    "Kiev": ("基辅", "Kyiv"), "Kiev City": ("基辅", "Kyiv"), "Kosovska Kamenica": ("卡梅尼察", "Kamenica"), "Priština": ("普里什蒂纳", "Pristina"),
    "Baykonur lease in Qyzylorda": ("拜科努尔", "Baikonur"),
}


def better(pair, country, province, city: bool):
    """pair 是 (中文, 英文)；country、province 是所在国家和省的中文名。"""
    zh, en = pair
    if country == "中国" and city:
        zh, en = CITIES.get((province, en), (zh, SPELLING.get(en, en)))
    else:
        zh, en = AREAS.get(en, (zh, en))
    # 英文里通行的写法不带长音和下加点（Osaka、Colombo 一类），越南地名什么符号都不带；Zürich、São Paulo 照旧
    if country == "越南":
        en = "".join(c for c in unicodedata.normalize("NFD", en.replace("Đ", "D").replace("đ", "d")) if not unicodedata.combining(c))
    else:
        en = unicodedata.normalize("NFC", re.sub("[\u0304\u0306\u0323]", "", unicodedata.normalize("NFD", en)))
    # “克洛维斯（新墨西哥州）”这类说明去掉；“刚果（布）”是国名的一部分，留着
    zh = zh if zh.startswith("刚果") else re.sub(r"(?<=.)（[^）]*）$", "", zh)
    return zh.translate(TRADITIONAL), en


def polish(data: dict) -> dict:
    """按上面的更正重排名字表。已经改过的再跑一遍，结果不变。"""
    names, table = [], {}

    def ref(pair):
        pair = tuple(pair)
        if pair not in table:
            table[pair] = len(names)
            names.append(pair)
        return table[pair]

    old = data["names"]
    zh = lambda i: old[i][0] if i >= 0 else None
    areas = [[*(ref(better(old[i], zh(a[0]), zh(a[1]), level == 2)) if i >= 0 else -1 for level, i in enumerate(a[:3])), a[3]] for a in data["areas"]]
    cities = [[*c[:4], ref(better(old[c[4]], zh(data["areas"][c[2]][0]), zh(data["areas"][c[2]][1]), True))] for c in data["cities"]]
    return {"names": names, "areas": areas, "cities": cities}
