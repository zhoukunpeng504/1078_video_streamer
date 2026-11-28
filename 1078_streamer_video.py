# coding:utf-8
__author__ = "zkp"
# create by zkp on 2022/1/17
# 1078rtp流 ----> httpflv
import copy
from gevent.monkey import patch_all;patch_all()
import gevent
from gevent.pool import Pool
import traceback
import psutil
from urllib import parse
import socket
import random
import os
import setproctitle
import hashlib, base64, struct, time
import requests
import datetime
import redis
from utils import process_task, _av_, request_utils, invite_api
import re
import json
from flask import Flask, request, render_template, Response
from flask_cors import CORS
from gevent.pywsgi import WSGIServer
import gzip
import bitstring
import pickle

INVITE_RETRIES = int(os.environ.get('JT1078_INVITE_RETRIES', '3'))
if INVITE_RETRIES < 0:
    raise ValueError('JT1078_INVITE_RETRIES 必须为非负整数')


# 当前流订阅信息
play_info = {}

# 当前所有收到的流
stream_list = {}

# 当前流的编码信息，key: (手机号, 通道号, 码流类型)，码流类型 0 为主码流、1 为子码流
stream_codec_info = {}

# JT/T 1078—2016 表 12：RTP 负载类型（PT）与音视频编码的对应关系。
# PT 是 RTP 头第 6 字节的低 7 位，不能通过“视频 I/P/B 帧类型”推断。
RTP_PAYLOAD_CODECS = {
    0: ('保留', 'unknown'),
    1: ('G.721', 'audio'), 2: ('G.722', 'audio'), 3: ('G.723', 'audio'),
    4: ('G.728', 'audio'), 5: ('G.729', 'audio'), 6: ('G.711A', 'audio'),
    7: ('G.711U', 'audio'), 8: ('G.726', 'audio'), 9: ('G.729A', 'audio'),
    10: ('DVI4_3', 'audio'), 11: ('DVI4_4', 'audio'),
    12: ('DVI4_8K', 'audio'), 13: ('DVI4_16K', 'audio'),
    14: ('LPC', 'audio'), 15: ('S16BE_STEREO', 'audio'),
    16: ('S16BE_MONO', 'audio'), 17: ('MPEGAUDIO', 'audio'),
    18: ('LPCM', 'audio'), 19: ('AAC', 'audio'), 20: ('WMA9STD', 'audio'),
    21: ('HEAAC', 'audio'), 22: ('PCM_VOICE', 'audio'),
    23: ('PCM_AUDIO', 'audio'), 24: ('AACLC', 'audio'), 25: ('MP3', 'audio'),
    26: ('ADPCMA', 'audio'), 27: ('MP4AUDIO', 'audio'), 28: ('AMR', 'audio'),
    91: ('透传', 'transparent'),
    98: ('H.264', 'video'), 99: ('H.265', 'video'),
    100: ('AVS', 'video'), 101: ('SVAC', 'video'),
}


def update_stream_codec_info(phone, channel, stream_type, payload_type, frame_type):
    """从 RTP PT 字段提取并缓存一路流当前使用的编码信息。"""
    codec, codec_media_type = RTP_PAYLOAD_CODECS.get(
        payload_type, (f'未知/自定义({payload_type})', 'unknown')
    )
    media_type = {
        '0000': 'video', '0001': 'video', '0010': 'video',
        '0011': 'audio', '0100': 'transparent',
    }.get(frame_type, 'unknown')
    info = {
        'codec': codec,
        'payload_type': payload_type,
        'media_type': media_type,
        'codec_media_type': codec_media_type,
        'updated_at': time.time(),
    }
    key = (phone, channel, stream_type)
    previous = stream_codec_info.get(key)
    stream_codec_info[key] = info

    # 同一编码会在每个 RTP 包中重复出现，只有首次发现或发生变化时才记录。
    if (previous is None or previous['codec'] != codec or
            previous['payload_type'] != payload_type or
            previous['media_type'] != media_type):
        print_to_logger(
            'stream codec detected:',
            {'phone': phone, 'channel': channel, 'stream_type': stream_type,
             'media_type': media_type, 'codec': codec, 'payload_type': payload_type}
        )
    return info


os.system("mkdir -p /data/rtp_streamer")

AUDIO_DICT = {'g711a': b'\x86','g711u': b'\x87', 'aac': b"\x93"}


with open("scripts/testdir/empty.g711a", "rb") as f:
    g711_test_data = f.read()


def print_to_logger(*args):
    now = datetime.datetime.now().isoformat(sep=' ', timespec='milliseconds')
    try:
        msg = " ".join([str(i) for i in args ])
        print(f"[{now}: INFO]:{msg}")
    except:
        pass


def gen_g711a_packet(phone_num, channel_num:int, seq_num:int, timestamp:int, info: bytes):
    '''
    :param phone_num:  手机号
    :param channel_num: 通道好
    :param seq_num:  包序号
    :param timestamp: 时间戳,以毫秒为单位。
    :param info: 数据内容
    :return:
    '''
    _h = b'\x30\x31\x63\x64\x81' + b'\x86'
    packet_num = 0
    data = info
    # print("gen...", cursor, len(data))
    if not data:
        return
    seq_ = bitstring.BitArray(length=16, uint=seq_num).bytes
    packet_num += 1
    phone_ = bitstring.BitArray(hex=f"0{phone_num}").bytes
    channel_ = bitstring.BitArray(uint=channel_num, length=8).bytes
    mark_ = b'\x30'
    timestamp_ = bitstring.BitArray(uint=timestamp, length=8 * 8).bytes
    len_ = bitstring.BitArray(length=16, uint=len(data)).bytes
    packet_data = _h + seq_ + phone_ + channel_ + mark_ + timestamp_ + len_ + data
    return packet_data


def stream_handle(sock, address):
    # 收1078 TCP视频流处理函数  主码流
    print("$$$ stream_handle", sock, address)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 20 * 1024 * 1024)
    global redis_url, stream_list, play_info
    # 尝试连接 redis
    try:
        redis_conn = redis.Redis.from_url(redis_url)
    except Exception as e:
        print_to_logger("$$$ conn redis error!", e)
        return

    last_data_time = time.time()
    buff = b''
    h264_frame = b''
    phone, channel = '', 0
    data_type_int = 0
    end = False
    offset_bit = 0

    while 1:
        if end:
            print_to_logger("$$$ END !!! push to is empty!!", (phone, channel, data_type_int))
            try:
                stream_list.pop((phone, channel, data_type_int))
            except:
                pass
            print_to_logger('$$$', (phone, channel, data_type_int), "no play client ! ", "finished!")
            break

        try:
            with gevent.Timeout(0.04) as _t:
                data = sock.recv(1024*1024*8)
                print_to_logger("recv data length" ,len(data))
                if not data:
                    print_to_logger("$$$ socket disconnected!", (phone, channel, data_type_int))
                    try:
                        stream_list.pop((phone, channel, data_type_int))
                    except:
                        pass
                    break
                last_data_time = time.time()
                buff += data
        except gevent.Timeout as e:
            pass
        except (Exception, BaseException) as _e:
            print_to_logger("$$$ Err", str(_e))
            pass
        now_time = time.time()
        if now_time - last_data_time >= 5:
            # 超过5秒未收到流，就断开连接
            print_to_logger("$$$ recv stream timeout 5 s!!!!", (phone, channel, data_type_int))
            try:
                stream_list.pop((phone, channel, data_type_int))
            except:
                pass
            break
        if not buff:
            continue
        else:
            while 1:
                start_pos = buff.find(b'\x30\x31\x63\x64')
                end_pos = buff[4:].find(b'\x30\x31\x63\x64')
                if start_pos >= 0 and end_pos >= 0:
                    packet_data = buff[start_pos:4 + end_pos]
                    buff = buff[4 + end_pos:]
                    packet_obj = bitstring.BitArray(packet_data[:30+4])
                    print("packet_obj", packet_obj[:512])
                    try:
                        packet_is_end = packet_obj[40]
                        packet_seqnum = packet_obj[48:64].uint
                        phone_num = packet_obj[64:112].hex #.lstrip("0")
                        # if phone_num[0] == '0':
                        #     phone_num = phone_num[1:]
                        #phone_num = packet_obj[64:112].hex  # .lstrip("0")
                        #if offset_bit == None:
                        if phone_num.startswith("00000000"):
                            # 10字节模式
                            offset_bit = 32
                            phone_num = packet_obj[64:112 + 32].hex.lstrip("0")
                        else:
                            phone_num = phone_num[1:]
                            offset_bit = 0
                        phone_num = phone_num.lstrip("0")
                        print("phone_num", [phone_num])

                        channel_num = packet_obj[112 + offset_bit:120 + offset_bit].uint
                        data_type = packet_obj[120 + offset_bit:124 + offset_bit].bin

                        # RTP 头第 6 字节：最高位是 M，低 7 位是 PT（编码类型）。
                        payload_type = packet_data[5] & 0x7f
                        assert phone_num, Exception("phone_num must not be empty")
                        #if phone_num:

                        phone,channel = phone_num, channel_num

                        stream_list[(phone, channel, data_type_int)] = sock
                        codec_info = update_stream_codec_info(
                            phone, channel, data_type_int, payload_type, data_type
                        )
                        if (codec_info['media_type'] != codec_info['codec_media_type'] and
                                codec_info['codec_media_type'] != 'unknown'):
                            print_to_logger(
                                'stream codec/frame-type mismatch:',
                                {'phone': phone, 'channel': channel,
                                 'frame_media_type': codec_info['media_type'],
                                 'codec': codec_info['codec'],
                                 'codec_media_type': codec_info['codec_media_type']}
                            )

                        # print([phone, channel, data_type_int])
                        push_to = play_info.get((phone, channel, data_type_int), [])
                        print_to_logger("phone channel data_type_int is_end ", (phone, channel, data_type,
                                                                                data_type_int, packet_is_end, push_to))
                        if not push_to:
                            for i in range(20):
                                gevent.sleep(0.1)
                                push_to = play_info.get((phone, channel, data_type_int), [])
                                if push_to:
                                    break
                            else:
                                end = True
                                break
                        if data_type in ('0000', '0001', '0010'):
                            # 视频帧
                            # 是否是关键帧
                            is_key = True if  data_type == '0000' else False
                            # split_packet_flag = packet_obj[124:128].bin
                            # timestamp = packet_obj[128:192].uint
                            # last_iframe_interval = packet_obj[192:208].uint
                            # last_frame_interval = packet_obj[208:224].uint
                            # packet_data_len = packet_obj[224:240].uint
                            # packet_h264_data = packet_data[30: 30+packet_data_len]

                            split_packet_flag = packet_obj[124 + offset_bit:128 + offset_bit].bin
                            timestamp = packet_obj[128 + offset_bit:192 + offset_bit].uint
                            last_iframe_interval = packet_obj[192 + offset_bit:208 + offset_bit].uint
                            last_frame_interval = packet_obj[208 + offset_bit:224 + offset_bit].uint
                            packet_data_len = packet_obj[224 + offset_bit:240 + offset_bit].uint
                            packet_h264_data = packet_data[30 + offset_bit: 30 + offset_bit + packet_data_len]

                            h264_frame += packet_h264_data
                            if packet_is_end:
                                print_to_logger("h26x_frame",
                                                bitstring.BitArray(h264_frame[:32]).hex)
                                json_data = pickle.dumps([h264_frame, is_key, timestamp, 0,
                                                          codec_info['codec']])

                                for redis_key in copy.deepcopy(push_to):
                                    try:
                                        llen = redis_conn.lpush(redis_key, json_data)
                                        if llen > 30000:
                                            push_to.remove(redis_key)
                                            redis_conn.delete(redis_key)
                                            print_to_logger(f"llen {llen} too big !! del key {redis_key}")
                                    except Exception as e:
                                        print_to_logger("lpush redis error!", str(e) )
                                        pass
                                h264_frame = b''
                        else:
                            # 音频帧
                            # 忽略音频帧
                            packet_data_len = packet_obj[224 + offset_bit:240 + offset_bit].uint
                            packet_data_ = packet_data[30 + offset_bit: 30 + offset_bit + packet_data_len]
                            print_to_logger("ignore audio frame",
                                            bitstring.BitArray(packet_data_[:32]).hex)
                            continue
                            print(packet_obj)
                            split_packet_flag = packet_obj[124:128].bin
                            timestamp = packet_obj[128:192].uint
                            packet_data_len = packet_obj[192:208].uint
                            audio_type = packet_obj[41:48].uint
                            audio_data = packet_data[26:26+packet_data_len] # 音频帧数据
                            print("g711 data debug", timestamp, len(audio_data))
                            if audio_type == 6: # G711A
                                print("音频帧 g711a",'phone ', phone_num, 'channel ', channel_num, timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))
                                json_data = pickle.dumps([audio_data, False, timestamp, 1])

                                with open("debug.g711a", 'ab+') as f:
                                    f.write(audio_data)
                                for redis_key in copy.deepcopy(push_to):
                                    try:
                                        llen = redis_conn.lpush(redis_key, json_data)
                                        if llen > 30000:
                                            push_to.remove(redis_key)
                                            redis_conn.delete(redis_key)
                                            print_to_logger(f"llen {llen} too big !! del key {redis_key}")
                                    except Exception as e:
                                        print_to_logger("lpush redis error!", str(e))
                                        pass

                            if audio_type == 7: # G711U
                                print("音频帧 g711u", timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))

                            if audio_type == 19: # AAC
                                print("音频帧 aac", timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))


                    except Exception as e:
                        print_to_logger("$$$ exception", str(e))
                        pass
                else:
                    break


# def stream_handle_1(sock, address):
#     # 收1078 TCP视频流处理函数  子码流
#     print("stream_handle_1", sock, address)
#     global redis_url, stream_list, play_info
#     # 尝试连接 redis
#     try:
#         redis_conn = redis.Redis.from_url(redis_url)
#     except Exception as e:
#         print_to_logger("conn redis error!", e)
#         return
#     last_data_time = time.time()
#     buff = b''
#     h264_frame = b''
#     phone, channel = '', 0
#     data_type_int = 1
#
#     while 1:
#         try:
#             with gevent.Timeout(0.04) as _t:
#                 data = sock.recv(1024*1024*4)
#                 if not data:
#                     print_to_logger("socket disconnected!")
#                     try:
#                         stream_list.pop((phone, channel, data_type_int))
#                     except:
#                         pass
#                     print((phone, channel, data_type_int), "finished!")
#                     return
#                 else:
#                     last_data_time = time.time()
#                     buff += data
#         except gevent.Timeout as e:
#             pass
#         except (Exception, BaseException) as _e:
#             print_to_logger("Err", str(_e))
#             pass
#         now_time = time.time()
#         if now_time - last_data_time >= 5:
#             # 超过5秒未收到流，就断开连接
#             print_to_logger("recv stream timeout 5 s!!!!")
#             try:
#                 stream_list.pop((phone, channel, data_type_int))
#             except:
#                 pass
#             print((phone, channel, data_type_int), "finished!")
#             return
#         if not buff:
#             continue
#         else:
#             while 1:
#                 start_pos = buff.find(b'\x30\x31\x63\x64')
#                 end_pos = buff[4:].find(b'\x30\x31\x63\x64')
#                 if start_pos >= 0 and end_pos >= 0:
#                     packet_data = buff[start_pos:4 + end_pos]
#                     buff = buff[4 + end_pos:]
#                     packet_obj = bitstring.BitArray(packet_data[:30])
#                     try:
#                         packet_is_end = packet_obj[40]
#                         packet_seqnum = packet_obj[48:64].uint
#                         phone_num = packet_obj[64:112].hex.lstrip("0")
#                         channel_num = packet_obj[112:120].uint
#                         data_type = packet_obj[120:124].bin
#                         if phone_num:
#                             phone,channel = phone_num, channel_num
#                             stream_list[(phone, channel, data_type_int)] = sock
#                         # print([phone, channel, data_type_int])
#                         push_to = play_info.get((phone, channel, data_type_int), [])
#                         if not push_to:
#                             try:
#                                 stream_list.pop((phone, channel, data_type_int))
#                             except:
#                                 pass
#                             print((phone, channel, data_type_int),"no play client ! " , "finished!")
#                             return
#
#                         if data_type in ('0000', '0001', '0010'):
#                             # 视频帧
#                             # 是否是关键帧
#                             is_key = True if  data_type == '0000' else False
#                             split_packet_flag = packet_obj[124:128].bin
#                             timestamp = packet_obj[128:192].uint
#                             last_iframe_interval = packet_obj[192:208].uint
#                             last_frame_interval = packet_obj[208:224].uint
#                             packet_data_len = packet_obj[224:240].uint
#                             packet_h264_data = packet_data[30: 30+packet_data_len]
#                             h264_frame += packet_h264_data
#                             if packet_is_end:
#                                 #print("packet", len(h264_frame), timestamp)
#                                 json_data = pickle.dumps([h264_frame, is_key, timestamp, 0])
#
#                                 for redis_key in copy.deepcopy(push_to):
#                                     try:
#                                         llen = redis_conn.lpush(redis_key, json_data)
#                                         if llen > 30000:
#                                             push_to.remove(redis_key)
#                                             redis_conn.delete(redis_key)
#                                             print_to_logger(f"llen {llen} too big !! del key {redis_key}")
#                                     except Exception as e:
#                                         print_to_logger("lpush redis error!", str(e) )
#                                         pass
#                                 h264_frame = b''
#                         else:
#                             # 音频帧
#                             print(packet_obj)
#                             split_packet_flag = packet_obj[124:128].bin
#                             timestamp = packet_obj[128:192].uint
#                             packet_data_len = packet_obj[192:208].uint
#                             audio_type = packet_obj[41:48].uint
#                             audio_data = packet_data[26:26+packet_data_len] # 音频帧数据
#                             print("g711 data debug", timestamp, len(audio_data))
#                             if audio_type == 6: # G711A
#                                 print("音频帧 g711a", timestamp, packet_is_end, split_packet_flag, packet_data_len,
#                                       len(bitstring.BitArray(audio_data).tobytes()),
#                                       bitstring.BitArray(audio_data))
#                                 json_data = pickle.dumps([audio_data, False, timestamp, 1])
#
#                                 for redis_key in copy.deepcopy(push_to):
#                                     try:
#                                         llen = redis_conn.lpush(redis_key, json_data)
#                                         if llen > 30000:
#                                             push_to.remove(redis_key)
#                                             redis_conn.delete(redis_key)
#                                             print_to_logger(f"llen {llen} too big !! del key {redis_key}")
#                                     except Exception as e:
#                                         print_to_logger("lpush redis error!", str(e))
#                                         pass
#
#                             if audio_type == 7: # G711U
#                                 print("音频帧 g711u", timestamp, packet_is_end, split_packet_flag, packet_data_len,
#                                       len(bitstring.BitArray(audio_data).tobytes()),
#                                       bitstring.BitArray(audio_data))
#
#                             if audio_type == 19: # AAC
#                                 print("音频帧 aac", timestamp, packet_is_end, split_packet_flag, packet_data_len,
#                                       len(bitstring.BitArray(audio_data).tobytes()),
#                                       bitstring.BitArray(audio_data))
#
#                             # print("音频帧", timestamp, packet_is_end, split_packet_flag, packet_data_len,
#                             #       len(bitstring.BitArray(audio_data).tobytes()),
#                             #       bitstring.BitArray(audio_data))
#
#
#                     except Exception as e:
#                         print_to_logger("exception", str(e))
#                         pass
#                 else:
#                     break

def stream_handle_1(sock, address):
    # 收1078 TCP视频流处理函数  子码流
    print("$$$ stream_handle_1", sock, address)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 20 * 1024 * 1024)
    global redis_url, stream_list, play_info
    # 尝试连接 redis
    try:
        redis_conn = redis.Redis.from_url(redis_url)
    except Exception as e:
        print_to_logger("$$$ conn redis error!", e)
        return

    last_data_time = time.time()
    buff = b''
    h264_frame = b''
    phone, channel = '', 0
    data_type_int = 1
    end = False

    offset_bit = 0

    while 1:
        if end:
            print_to_logger("$$$ END !!! push to is empty!!", (phone, channel, data_type_int))
            try:
                stream_list.pop((phone, channel, data_type_int))
            except:
                pass
            print_to_logger('$$$', (phone, channel, data_type_int), "no play client ! ", "finished!")
            break

        try:
            with gevent.Timeout(0.04) as _t:
                data = sock.recv(1024*1024*4)
                if not data:
                    print_to_logger("$$$ socket disconnected!", (phone, channel, data_type_int))
                    try:
                        stream_list.pop((phone, channel, data_type_int))
                    except:
                        pass
                    break
                last_data_time = time.time()
                buff += data
        except gevent.Timeout as e:
            pass
        except (Exception, BaseException) as _e:
            print_to_logger("$$$ Err", str(_e))
            pass
        now_time = time.time()
        if now_time - last_data_time >= 5:
            # 超过5秒未收到流，就断开连接
            print_to_logger("$$$ recv stream timeout 5 s!!!!", (phone, channel, data_type_int))
            try:
                stream_list.pop((phone, channel, data_type_int))
            except:
                pass
            break
        if not buff:
            continue
        else:
            while 1:
                start_pos = buff.find(b'\x30\x31\x63\x64')
                end_pos = buff[4:].find(b'\x30\x31\x63\x64')
                if start_pos >= 0 and end_pos >= 0:
                    packet_data = buff[start_pos:4 + end_pos]
                    buff = buff[4 + end_pos:]
                    packet_obj = bitstring.BitArray(packet_data[:34])
                    print("packet_obj", packet_obj[:512])
                    try:
                        packet_is_end = packet_obj[40]
                        packet_seqnum = packet_obj[48:64].uint
                        phone_num = packet_obj[64:112].hex  #.lstrip("0")
                        #if offset_bit == None:
                        if phone_num.startswith("00000000"):
                            # 10字节模式
                            offset_bit = 32
                            phone_num = packet_obj[64:112+32].hex.lstrip("0")
                        else:
                            phone_num = phone_num.lstrip("0")
                            offset_bit = 0
                        phone_num = phone_num.lstrip("0")
                        print("phone_num", [phone_num])
                        channel_num = packet_obj[112+offset_bit:120+offset_bit].uint
                        data_type = packet_obj[120+offset_bit:124+offset_bit].bin
                        # RTP 头第 6 字节：最高位是 M，低 7 位是 PT（编码类型）。
                        payload_type = packet_data[5] & 0x7f
                        assert phone_num, Exception('phone_num must not be empty!')
                        #if phone_num:
                        phone,channel = phone_num, channel_num
                        stream_list[(phone, channel, data_type_int)] = sock
                        codec_info = update_stream_codec_info(
                            phone, channel, data_type_int, payload_type, data_type
                        )
                        if (codec_info['media_type'] != codec_info['codec_media_type'] and
                                codec_info['codec_media_type'] != 'unknown'):
                            print_to_logger(
                                'stream codec/frame-type mismatch:',
                                {'phone': phone, 'channel': channel,
                                 'frame_media_type': codec_info['media_type'],
                                 'codec': codec_info['codec'],
                                 'codec_media_type': codec_info['codec_media_type']}
                            )
                        # print([phone, channel, data_type_int])
                        push_to = play_info.get((phone, channel, data_type_int), [])
                        if not push_to:
                            for i in range(20):
                                gevent.sleep(0.1)
                                push_to = play_info.get((phone, channel, data_type_int), [])
                                if push_to:
                                    break
                            else:
                                end = True
                                break

                        if data_type in ('0000', '0001', '0010'):
                            # 视频帧
                            # 是否是关键帧
                            is_key = True if  data_type == '0000' else False
                            split_packet_flag = packet_obj[124+offset_bit:128+offset_bit].bin
                            timestamp = packet_obj[128+offset_bit:192+offset_bit].uint
                            last_iframe_interval = packet_obj[192+offset_bit:208+offset_bit].uint
                            last_frame_interval = packet_obj[208+offset_bit:224+offset_bit].uint
                            packet_data_len = packet_obj[224+offset_bit:240+offset_bit].uint
                            packet_h264_data = packet_data[30+offset_bit: 30+offset_bit+packet_data_len]
                            h264_frame += packet_h264_data
                            if packet_is_end:
                                json_data = pickle.dumps([h264_frame, is_key, timestamp, 0,
                                                          codec_info['codec']])
                                for redis_key in copy.deepcopy(push_to):
                                    try:
                                        llen = redis_conn.lpush(redis_key, json_data)
                                        if llen > 30000:
                                            push_to.remove(redis_key)
                                            redis_conn.delete(redis_key)
                                            print_to_logger(f"llen {llen} too big !! del key {redis_key}")
                                    except Exception as e:
                                        print_to_logger("lpush redis error!", str(e) )
                                        pass
                                h264_frame = b''
                        else:
                            # 音频帧
                            print(packet_obj)
                            continue
                            split_packet_flag = packet_obj[124:128].bin
                            timestamp = packet_obj[128:192].uint
                            packet_data_len = packet_obj[192:208].uint
                            audio_type = packet_obj[41:48].uint
                            audio_data = packet_data[26:26+packet_data_len] # 音频帧数据
                            print("g711 data debug", timestamp, len(audio_data))
                            if audio_type == 6: # G711A
                                print("音频帧 g711a", timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))
                                json_data = pickle.dumps([audio_data, False, timestamp, 1])

                                for redis_key in copy.deepcopy(push_to):
                                    try:
                                        llen = redis_conn.lpush(redis_key, json_data)
                                        if llen > 30000:
                                            push_to.remove(redis_key)
                                            redis_conn.delete(redis_key)
                                            print_to_logger(f"llen {llen} too big !! del key {redis_key}")
                                    except Exception as e:
                                        print_to_logger("lpush redis error!", str(e))
                                        pass

                            if audio_type == 7: # G711U
                                print("音频帧 g711u", timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))

                            if audio_type == 19: # AAC
                                print("音频帧 aac", timestamp, packet_is_end, split_packet_flag, packet_data_len,
                                      len(bitstring.BitArray(audio_data).tobytes()),
                                      bitstring.BitArray(audio_data))


                    except Exception as e:
                        print_to_logger("$$$ exception", str(e))
                        pass
                else:
                    break




class Header(object):
    __slots__ = ('fin', 'mask', 'opcode', 'flags', 'length')

    FIN_MASK = 0x80
    OPCODE_MASK = 0x0f
    MASK_MASK = 0x80
    LENGTH_MASK = 0x7f

    RSV0_MASK = 0x40
    RSV1_MASK = 0x20
    RSV2_MASK = 0x10

    # bitwise mask that will determine the reserved bits for a frame header
    HEADER_FLAG_MASK = RSV0_MASK | RSV1_MASK | RSV2_MASK

    def __init__(self, fin=0, opcode=0, flags=0, length=0):
        self.mask = ''
        self.fin = fin
        self.opcode = opcode
        self.flags = flags
        self.length = length

    def mask_payload(self, payload):
        payload = bytearray(payload)
        mask = bytearray(self.mask)

        for i in range(self.length):
            payload[i] ^= mask[i % 4]

        return payload

    # it's the same operation
    unmask_payload = mask_payload

    def __repr__(self):
        opcodes = {
            0: 'continuation(0)',
            1: 'text(1)',
            2: 'binary(2)',
            8: 'close(8)',
            9: 'ping(9)',
            10: 'pong(10)'
        }
        flags = {
            0x40: 'RSV1 MASK',
            0x20: 'RSV2 MASK',
            0x10: 'RSV3 MASK'
        }

        return ("<Header fin={0} opcode={1} length={2} flags={3} mask={4} at "
                "0x{5:x}>").format(
                    self.fin,
                    opcodes.get(self.opcode, 'reserved({})'.format(self.opcode)),
                    self.length,
                    flags.get(self.flags, 'reserved({})'.format(self.flags)),
                    self.mask, id(self)
        )

    @classmethod
    def decode_header(cls, stream):
        """
        Decode a WebSocket header.

        :param stream: A file like object that can be 'read' from.
        :returns: A `Header` instance.
        """
        read = stream.read
        data = read(2)

        if len(data) != 2:
            raise Exception("Unexpected EOF while decoding header")

        first_byte, second_byte = struct.unpack('!BB', data)

        header = cls(
            fin=first_byte & cls.FIN_MASK == cls.FIN_MASK,
            opcode=first_byte & cls.OPCODE_MASK,
            flags=first_byte & cls.HEADER_FLAG_MASK,
            length=second_byte & cls.LENGTH_MASK)

        has_mask = second_byte & cls.MASK_MASK == cls.MASK_MASK

        if header.opcode > 0x07:
            if not header.fin:
                raise Exception(
                    "Received fragmented control frame: {0!r}".format(data))

            # Control frames MUST have a payload length of 125 bytes or less
            if header.length > 125:
                raise Exception(
                    "Control frame cannot be larger than 125 bytes: "
                    "{0!r}".format(data))

        if header.length == 126:
            # 16 bit length
            data = read(2)

            if len(data) != 2:
                raise Exception('Unexpected EOF while decoding header')

            header.length = struct.unpack('!H', data)[0]
        elif header.length == 127:
            # 64 bit length
            data = read(8)

            if len(data) != 8:
                raise Exception('Unexpected EOF while decoding header')

            header.length = struct.unpack('!Q', data)[0]

        if has_mask:
            mask = read(4)

            if len(mask) != 4:
                raise Exception('Unexpected EOF while decoding header')

            header.mask = mask

        return header

    @classmethod
    def encode_header(cls, fin, opcode, mask, length, flags):
        """
        Encodes a WebSocket header.

        :param fin: Whether this is the final frame for this opcode.
        :param opcode: The opcode of the payload, see `OPCODE_*`
        :param mask: Whether the payload is masked.
        :param length: The length of the frame.
        :param flags: The RSV* flags.
        :return: A bytestring encoded header.
        """
        first_byte = opcode
        second_byte = 0
        extra = b""
        result = bytearray()

        if fin:
            first_byte |= cls.FIN_MASK

        if flags & cls.RSV0_MASK:
            first_byte |= cls.RSV0_MASK

        if flags & cls.RSV1_MASK:
            first_byte |= cls.RSV1_MASK

        if flags & cls.RSV2_MASK:
            first_byte |= cls.RSV2_MASK

        # now deal with length complexities
        if length < 126:
            second_byte += length
        elif length <= 0xffff:
            second_byte += 126
            extra = struct.pack('!H', length)
        elif length <= 0xffffffffffffffff:
            second_byte += 127
            extra = struct.pack('!Q', length)
        else:
            raise Exception("too large frame")

        if mask:
            second_byte |= cls.MASK_MASK

        result.append(first_byte)
        result.append(second_byte)
        result.extend(extra)

        if mask:
            result.extend(mask)

        return result



def handle(sock, address):
    global play_info #, invite_api
    print_to_logger("connected", os.getpid(), sock, address, time.time())
    request_info = b''
    try:
        with gevent.Timeout(2):
            while 1:
                request_info += sock.recv(1024 * 1024)
                if b'\r\n\r\n' in request_info:
                    _ = re.search(br"[cC]ontent-[lL]ength: (\d+)", request_info)
                    # print("_", _)
                    if _:
                        length = int(_.groups()[0])
                        content = request_info.split(b'\r\n\r\n')[1]
                        if len(content) >= length:
                            break
                    else:
                        break
                gevent.sleep(0.01)
    except (Exception, BaseException) as e:
        print_to_logger("connection read header failed!!", sock, str(e), request_info)
    #print(sock, time.time(),"request_info", request_info)
    try:
        request = request_utils.Request(request_info)
    except Exception as e:
        print_to_logger("error! parse http request failed !", str(e))
        return

    # 视频流播放特定地址格式
    _m = re.match("^/live/(\d+)_(\d+)_([0-1])\.live\.flv", request.path)
    if (request.path.startswith("/live/") and _m):
        # 视频
        phone_num, channel_num, _stream_type = _m.groups()
        # phone_num = phone_num[-11:]
        channel_num = int(channel_num)
        data_type = int(_stream_type)
        # 流媒体播放逻辑
        if request.headers.get("Upgrade") == 'websocket':
            is_websocket = True
            ws_key = request.headers.get('Sec-WebSocket-Key', '')
        else:
            is_websocket = False
            ws_key = ''

        #if not is_websocket:
        sock.send(b"HTTP/1.1 200 OK\r\n" +
                  b"Access-Control-Allow-Methods: GET, OPTIONS\r\n"+
                  b"Access-Control-Allow-Origin: *\r\n"+
                  b"Access-Control-Allow-Credentials: true\r\n" +
                  b"Content-Type: video/x-flv\r\n"+
                  b"\r\n")

        #print_to_logger("send http header", time.time())

        redis_conn = redis.Redis.from_url(redis_url)
        h264_queue_key = f"httpflv_queue_{phone_num}_{channel_num}_h264" + str(random.random())
        flv_queue_key = f"httpflv_queue_{phone_num}_{channel_num}_flv" + str(random.random())
        if (phone_num, channel_num, data_type) in play_info:
            play_info[(phone_num, channel_num, data_type)].append(h264_queue_key)
        else:
            play_info[(phone_num, channel_num, data_type)] = [h264_queue_key]

        print("stream_list", stream_list)

        # 如果当前没有该视频流，则发起请求取流
        if (phone_num, channel_num, data_type) not in stream_list:
            def _invite():
                for i in range(INVITE_RETRIES):
                    # 取流重试次数可通过环境变量配置，默认保持原有的3次
                    invite_api.invite_video(phone_num, channel_num, media_type=0,
                                            stream_type=data_type,
                                            #port = ( 22222 if data_type==0 else 22219)
                                            )  # 发起实时取流请求
                    gevent.sleep(4)
                    print("stream_list", stream_list, (phone_num, channel_num, data_type))
                    if (phone_num, channel_num, data_type) in  stream_list:
                        return
            gevent.spawn(_invite)

        # 启动转码进程
        task_id = process_task.run_task(_av_.av_function, (h264_queue_key,flv_queue_key, redis_url, os.getpid(),
                                                           phone_num, channel_num),
                            {"video": True,
                             'audio': False  , # if 'audio' in request.full_path else False,
                             'proc_name': 'av_video'},)
        print_to_logger("invite_camera...", time.time(),
                        "task_id", task_id, "mypid", os.getpid())
        last_data_time = time.time()
        print_to_logger("last_data_time", last_data_time)
        while 1:
            # 如果socket被关闭 或者 超过15秒未获取到数据
            if time.time() - last_data_time > 15:
                print_to_logger("last data time > 15 s  end .....", )
                break
            try:
                info = redis_conn.lpop(flv_queue_key)
                assert len(info) > 0
                # gevent.sleep(0.001)
                #print(time.time(),"info len", len(info))
            except Exception as e:
                gevent.sleep(0.1)
            else:
                last_data_time = time.time()
                #print_to_logger("send ...", time.time())
                if not is_websocket:
                    try:
                        sock.sendall(info)
                    except Exception as e:
                        print_to_logger("sock.sendall error", str(e))
                        break
                else:
                    header = Header.encode_header(True, 0x02, b'', len(info), 0)
                    try:
                        sock.sendall(header+info)
                    except Exception as e:
                        print_to_logger("sock.sendall error", str(e))
                        break

        # 1秒后再执行后续操作
        # gevent.sleep(1)
        try:
            play_info[(phone_num, channel_num, data_type)].remove(h264_queue_key)
        except:
            pass
        print_to_logger("kill", play_info, (phone_num, channel_num, data_type))

        try:
            with open(f"/tmp/process_task/pids/{task_id}", "r") as f:
                worker_pid = int(f.read())
        except:
            print_to_logger("cant find pid!")
        else:
            try:
                p_obj = psutil.Process(pid=worker_pid)
                p_obj.send_signal(9)
                p_obj.kill()
            except Exception as e:
                print_to_logger(str(e))
                pass
            try:
                p_obj.wait()
            except:
                pass
        redis_conn.delete(flv_queue_key)
        redis_conn.close()

    else:
        content = b'404 Not Found!!!'
        sock.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length:%s\r\n\r\n%s" % (
            str(len(content)).encode('utf-8'), content))
        sock.close()
        return


if __name__ == '__main__':
    import sys
    if not invite_api.invite_api:
        raise ValueError("请设置 JT1078_INVITE_URL，指向 JT/T 808 平台的实时取流接口")
    # 进程title设置
    setproctitle.setproctitle("1078_video_server")
    pool = Pool(1000)
    from gevent.server import StreamServer
    recv_stream_port =22222     # 接收主码流
    recv_stream_port_1 = 22219  # 接收子码流
    flv_port = 22221
    # 启动收流TCP server 接收音视频流-主码流
    server_recv_stream = StreamServer(('', int(recv_stream_port)), stream_handle, spawn=pool)
    server_recv_stream.start()
    server_recv_stream.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024 * 1024 * 32)

    # 启动收流TCP server 接收音视频流-子码流
    server_recv_stream_1 = StreamServer(('', int(recv_stream_port_1)), stream_handle_1, spawn=pool)
    server_recv_stream_1.start()
    server_recv_stream_1.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024 * 1024 * 32)

    # 启动FLV server
    server = StreamServer(('', int(flv_port)), handle, spawn=pool)
    server.start()
    server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024 * 1024 * 32)
    redis_url = os.environ.get("REDIS_URL", 'redis://127.0.0.1:6379/0')
    try:
        assert redis.Redis.from_url(redis_url).ping() == True
    except:
        raise Exception("redis 无法连接！"+ redis_url)
    print("redis_url", redis_url)
    print(f'recvstream_server start {recv_stream_port}..', time.time())
    print(f'httpflv_server start {flv_port}..', time.time())
    server.serve_forever()
