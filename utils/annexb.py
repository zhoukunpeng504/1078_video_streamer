# coding:utf-8
# write by zkp
def to_annexb(
    data: bytes,
    *,
    length_size = None,
    input_format: str = "auto",
) -> bytes:
    """
    将 AVCC/HVCC 长度前缀格式的视频包转换为 Annex B。

    data:
        完整的 NAL 数据包，可包含多个 NAL。
        不适用于 MP4 文件本身或 avcC/hvcC 配置记录。
    length_size:
        NAL 长度字段占用的字节数；None 表示自动尝试 4、2、1。
    input_format:
        auto   : 优先识别 Annex B，否则尝试长度前缀格式。
        annexb : 原样返回。
        avcc / hvcc : 强制按长度前缀格式解析。

    转换后每个 NAL 使用四字节起始码。
    已有 Annex B 原样返回，包括使用三字节起始码的情况。
    无法解析或长度字段存在歧义时抛出 ValueError。
    """
    if not isinstance(data, bytes):
        raise TypeError("data 必须是 bytes")

    if input_format not in ("auto", "annexb", "avcc", "hvcc"):
        raise ValueError("input_format 必须是 auto/annexb/avcc/hvcc")

    if length_size is not None and length_size not in (1, 2, 4):
        raise ValueError("length_size 必须是 1、2 或 4")

    if not data or input_format == "annexb":
        return data

    if input_format == "auto":
        # 识别 00 00 01、00 00 00 01，以及前面带额外零字节的情况。
        i = 0
        while i < len(data) and data[i] == 0:
            i += 1
        if i >= 2 and i < len(data) and data[i] == 1:
            return data

    def convert(size: int):
        pos = 0
        out = bytearray()

        while pos < len(data):
            if len(data) - pos < size:
                return None  # 长度字段不完整

            n = int.from_bytes(data[pos:pos + size], "big")
            pos += size

            if n == 0 or n > len(data) - pos:
                return None  # NAL 长度无效或数据被截断

            out.extend(b"\x00\x00\x00\x01")
            out.extend(data[pos:pos + n])
            pos += n

        return bytes(out)

    sizes = (length_size,) if length_size is not None else (4, 2, 1)
    candidates = []

    for size in sizes:
        result = convert(size)
        if result is not None:
            candidates.append(result)

    if not candidates:
        raise ValueError("无法识别：长度前缀无效、数据不完整或输入不是 NAL 数据包")

    if len(candidates) > 1:
        raise ValueError("长度前缀存在歧义，请显式指定 length_size")

    return candidates[0]