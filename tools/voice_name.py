"""Shared name checks for the installer and voice runtime. No audio imports."""
import re


ADDRESS = re.compile(r"^(?:第?(?:10|[一二三四五六七八九十1-9])(?:号|[和与、,])|全体|全部|全队|大家|所有人|你们)")
RESERVED = re.compile(r"不|别|没|莫|勿|如果|假如|假设|要是|说|喊|叫|命令|取消|不要|回来|停下|打这个|保护我|奶我")


def validate_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[\u3400-\u9fffA-Za-z]{2,16}", name)
            or ADDRESS.match(name) or RESERVED.search(name)):
        raise ValueError("invalid voice name")
    return name
