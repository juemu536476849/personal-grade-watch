# -*- coding: utf-8 -*-
"""中国农业大学统一身份认证（CAS / tpass）前端加密算法的 Python 实现。

来源：`onecas.cau.edu.cn/tpass/comm/js/des.js` 中的 `strEnc`，逐行照搬。

重要说明
--------
这 **不是标准 DES**。原 JS 的 initPermute / expandPermute / pPermute /
finallyPermute / generateKeys 都使用了自定义的位序与下标映射，
必须按原样复刻，不能替换为教科书 DES 的置换表，否则结果不一致。

已用 Node.js 执行原始 des.js 的结果作为基准做过比对：
含中文、超长串、空串、单字符等 6 组用例，逐字节一致。

用法::

    from jw_des import str_enc
    rsa = str_enc(username + password + lt, "1", "2", "3")
"""

from __future__ import annotations


# ---------------------------------------------------------------- 基础映射
def _bt4_to_hex(binary: str) -> str:
    return {"0000": "0", "0001": "1", "0010": "2", "0011": "3",
            "0100": "4", "0101": "5", "0110": "6", "0111": "7",
            "1000": "8", "1001": "9", "1010": "A", "1011": "B",
            "1100": "C", "1101": "D", "1110": "E", "1111": "F"}[binary]


def _get_box_binary(i: int) -> str:
    return f"{i:04b}"


def _str_to_bt(string: str) -> list[int]:
    """字符串 -> 64 位数组。对应 JS `strToBt`（不足 4 字符补 0）。"""
    leng = len(string)
    bt = [0] * 64
    if leng < 4:
        for i in range(leng):
            k = ord(string[i])
            for j in range(16):
                pow_ = 1
                for _ in range(15, j, -1):
                    pow_ *= 2
                bt[16 * i + j] = int(k / pow_) % 2
        for p in range(leng, 4):
            for q in range(16):
                pow_ = 1
                for _ in range(15, q, -1):
                    pow_ *= 2
                bt[16 * p + q] = 0
    else:
        for i in range(4):
            k = ord(string[i])
            for j in range(16):
                pow_ = 1
                for _ in range(15, j, -1):
                    pow_ *= 2
                bt[16 * i + j] = int(k / pow_) % 2
    return bt


def _bt64_to_hex(byte_data: list[int]) -> str:
    """64 位数组 -> 16 位十六进制字符串。对应 JS `bt64ToHex`。"""
    hex_ = ""
    for i in range(16):
        bt = "".join(str(byte_data[i * 4 + j]) for j in range(4))
        hex_ += _bt4_to_hex(bt)
    return hex_


def _get_key_bytes(key: str) -> list[list[int]]:
    """密钥按 4 字符切块，每块转 64 位。对应 JS `getKeyBytes`。"""
    key_bytes: list[list[int]] = []
    leng = len(key)
    iterator = leng // 4
    remainder = leng % 4
    for i in range(iterator):
        key_bytes.append(_str_to_bt(key[i * 4:i * 4 + 4]))
    if remainder > 0:
        key_bytes.append(_str_to_bt(key[iterator * 4:leng]))
    return key_bytes


# ---------------------------------------------------------------- 置换表
# 以下下标序列逐行照搬自 des.js 的 initPermute / expandPermute / pPermute /
# finallyPermute / generateKeys，请勿替换为标准 DES 表。
_P_BOX = [15, 6, 19, 20, 28, 11, 27, 16, 0, 14, 22, 25, 4, 17, 30, 9,
          1, 7, 23, 13, 31, 26, 2, 8, 18, 12, 29, 5, 21, 10, 3, 24]

_FP_BOX = [39, 7, 47, 15, 55, 23, 63, 31, 38, 6, 46, 14, 54, 22, 62, 30,
           37, 5, 45, 13, 53, 21, 61, 29, 36, 4, 44, 12, 52, 20, 60, 28,
           35, 3, 43, 11, 51, 19, 59, 27, 34, 2, 42, 10, 50, 18, 58, 26,
           33, 1, 41, 9, 49, 17, 57, 25, 32, 0, 40, 8, 48, 16, 56, 24]

# generateKeys 中 tempKey 的 48 个下标
_TEMP_KEY_IDX = [13, 16, 10, 23, 0, 4, 2, 27, 14, 5, 20, 9, 22, 18, 11, 3,
                 25, 7, 15, 6, 26, 19, 12, 1, 40, 51, 30, 36, 46, 54, 29, 39,
                 50, 44, 32, 47, 43, 48, 38, 55, 33, 52, 45, 41, 49, 35, 28, 31]

_LOOP = [1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1]

_S_BOXES = [
    [[14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7],
     [0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8],
     [4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0],
     [15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13]],
    [[15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10],
     [3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5],
     [0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15],
     [13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9]],
    [[10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8],
     [13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1],
     [13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7],
     [1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12]],
    [[7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15],
     [13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9],
     [10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4],
     [3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14]],
    [[2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9],
     [14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6],
     [4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14],
     [11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3]],
    [[12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11],
     [10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8],
     [9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6],
     [4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13]],
    [[4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1],
     [13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6],
     [1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2],
     [6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12]],
    [[13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7],
     [1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2],
     [7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8],
     [2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11]],
]


# ---------------------------------------------------------------- 轮函数
def _init_permute(original_data: list[int]) -> list[int]:
    ip_byte = [0] * 64
    i, m, n = 0, 1, 0
    while i < 4:
        j, k = 7, 0
        while j >= 0:
            ip_byte[i * 8 + k] = original_data[j * 8 + m]
            ip_byte[i * 8 + k + 32] = original_data[j * 8 + n]
            j -= 1
            k += 1
        i += 1
        m += 2
        n += 2
    return ip_byte


def _expand_permute(right_data: list[int]) -> list[int]:
    ep_byte = [0] * 48
    for i in range(8):
        ep_byte[i * 6 + 0] = right_data[31] if i == 0 else right_data[i * 4 - 1]
        ep_byte[i * 6 + 1] = right_data[i * 4 + 0]
        ep_byte[i * 6 + 2] = right_data[i * 4 + 1]
        ep_byte[i * 6 + 3] = right_data[i * 4 + 2]
        ep_byte[i * 6 + 4] = right_data[i * 4 + 3]
        ep_byte[i * 6 + 5] = right_data[0] if i == 7 else right_data[i * 4 + 4]
    return ep_byte


def _p_permute(s_box_byte: list[int]) -> list[int]:
    return [s_box_byte[idx] for idx in _P_BOX]


def _finally_permute(end_byte: list[int]) -> list[int]:
    return [end_byte[idx] for idx in _FP_BOX]


def _xor(byte_one: list[int], byte_two: list[int]) -> list[int]:
    return [a ^ b for a, b in zip(byte_one, byte_two)]


def _s_box_permute(expand_byte: list[int]) -> list[int]:
    s_box_byte = [0] * 32
    for m in range(8):
        i = expand_byte[m * 6 + 0] * 2 + expand_byte[m * 6 + 5]
        j = (expand_byte[m * 6 + 1] * 8 + expand_byte[m * 6 + 2] * 4
             + expand_byte[m * 6 + 3] * 2 + expand_byte[m * 6 + 4])
        binary = _get_box_binary(_S_BOXES[m][i][j])
        for k in range(4):
            s_box_byte[m * 4 + k] = int(binary[k])
    return s_box_byte


def _generate_keys(key_byte: list[int]) -> list[list[int]]:
    key = [0] * 56
    for i in range(7):
        for j in range(8):
            key[i * 8 + j] = key_byte[8 * (7 - j) + i]

    keys = []
    for i in range(16):
        for _ in range(_LOOP[i]):
            temp_left = key[0]
            temp_right = key[28]
            for k in range(27):
                key[k] = key[k + 1]
                key[28 + k] = key[29 + k]
            key[27] = temp_left
            key[55] = temp_right
        keys.append([key[idx] for idx in _TEMP_KEY_IDX])
    return keys


def _enc(data_byte: list[int], key_byte: list[int]) -> list[int]:
    """单块 64 位加密。对应 JS `enc`。"""
    keys = _generate_keys(key_byte)
    ip_byte = _init_permute(data_byte)
    ip_left = [ip_byte[k] for k in range(32)]
    ip_right = [ip_byte[32 + k] for k in range(32)]

    for i in range(16):
        temp_left = list(ip_left)
        ip_left = list(ip_right)
        temp_right = _xor(
            _p_permute(_s_box_permute(_xor(_expand_permute(ip_right), keys[i]))),
            temp_left,
        )
        ip_right = list(temp_right)

    final_data = [0] * 64
    for i in range(32):
        final_data[i] = ip_right[i]
        final_data[32 + i] = ip_left[i]
    return _finally_permute(final_data)


def _apply_keys(bt: list[int], key_sets: list[list[list[int]]]) -> list[int]:
    temp = list(bt)
    for ks in key_sets:
        for k in ks:
            temp = _enc(temp, k)
    return temp


# ---------------------------------------------------------------- 对外接口
def str_enc(data: str, first_key: str, second_key: str, third_key: str) -> str:
    """复刻 des.js 的 `strEnc`。

    登录表单用法::

        str_enc(username + password + lt, "1", "2", "3")

    规则：三段密钥依次施加；data 长度 >= 4 时按 4 字符分组，
    末段不足 4 字符由 ``_str_to_bt`` 自动补零。
    """
    leng = len(data)
    key_sets = [
        _get_key_bytes(k) for k in (first_key, second_key, third_key) if k
    ]

    if leng == 0:
        return ""
    if leng < 4:
        return _bt64_to_hex(_apply_keys(_str_to_bt(data), key_sets))

    enc_data = ""
    iterator = leng // 4
    remainder = leng % 4
    for i in range(iterator):
        enc_data += _bt64_to_hex(_apply_keys(_str_to_bt(data[i * 4:i * 4 + 4]), key_sets))
    if remainder > 0:
        enc_data += _bt64_to_hex(_apply_keys(_str_to_bt(data[iterator * 4:leng]), key_sets))
    return enc_data


if __name__ == "__main__":
    # 自检：与 Node 执行原始 des.js 的基准结果比对
    CASES = [
        ("abc", "39644174795FB4D0"),
        ("a", "A62B4F77D5F8C6C7"),
        ("", ""),
        ("中文字符测试", "C7CAD5F0F075E7DBECDF711BBA3BBCDB"),
        ("12345678901234567890",
         "C1BB5938DF9F2190B89172CB54C8C33AC5A7F57F0E26D134B490F7A15590EEB1DBACF65F20D938D9"),
    ]
    passed = 0
    for src, expect in CASES:
        got = str_enc(src, "1", "2", "3")
        ok = got == expect
        passed += ok
        print(f"{'[OK]  ' if ok else '[FAIL]'} {src!r}")
        if not ok:
            print(f"        expect={expect}")
            print(f"        got   ={got}")
    print(f"\n自检: {passed}/{len(CASES)} 通过")
