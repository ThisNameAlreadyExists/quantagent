"""Sample A-share universe: sector map, names, helpers used by the trend
recommendation engine and demo. In production this comes from PostgreSQL +
行情主数据; here it is a deterministic in-code snapshot.
"""

from __future__ import annotations

SECTOR_MAP: dict[str, list[str]] = {
    "半导体": ["600584.SH", "002371.SZ", "603986.SH"],
    "新能源": ["300750.SZ", "002594.SZ", "601012.SH"],
    "人工智能": ["002230.SZ", "688111.SH", "300308.SZ"],
    "医药": ["600276.SH", "300760.SZ", "603259.SH"],
    "军工": ["600760.SH", "002179.SZ", "600893.SH"],
    "银行": ["600036.SH", "601398.SH", "601288.SH"],
    "消费": ["600519.SH", "000858.SZ", "600887.SH"],
    "汽车": ["601633.SH", "000625.SZ", "600104.SH"],
}

NAMES: dict[str, str] = {
    "600584.SH": "长电科技", "002371.SZ": "北方华创", "603986.SH": "兆易创新",
    "300750.SZ": "宁德时代", "002594.SZ": "比亚迪", "601012.SH": "隆基绿能",
    "002230.SZ": "科大讯飞", "688111.SH": "金山办公", "300308.SZ": "中际旭创",
    "600276.SH": "恒瑞医药", "300760.SZ": "迈瑞医疗", "603259.SH": "药明康德",
    "600760.SH": "中航沈飞", "002179.SZ": "中航光电", "600893.SH": "航发动力",
    "600036.SH": "招商银行", "601398.SH": "工商银行", "601288.SH": "农业银行",
    "600519.SH": "贵州茅台", "000858.SZ": "五粮液", "600887.SH": "伊利股份",
    "601633.SH": "长城汽车", "000625.SZ": "长安汽车", "600104.SH": "上汽集团",
}


def all_instruments() -> list[str]:
    out: list[str] = []
    for codes in SECTOR_MAP.values():
        out.extend(codes)
    return out


def name_of(instrument: str) -> str:
    return NAMES.get(instrument, instrument)


def instrument_sector(instrument: str) -> str | None:
    for sector, codes in SECTOR_MAP.items():
        if instrument in codes:
            return sector
    return None
