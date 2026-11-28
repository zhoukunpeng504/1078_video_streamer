# coding:utf-8
__author__ = "zkp"
# create by zkp on 2022/8/4


def av_function(h264_queue_key,flv_queue_key, redis_url, main_process_pid,
                phone_num, channel_num,
                video=True,
                audio=False,
                proc_name='av_function',
                codec_name='h264'):
    import time, av
    av.logging.set_level(av.logging.CRITICAL)
    print("start av_ function", time.time(), h264_queue_key, flv_queue_key)
    import setproctitle
    setproctitle.setproctitle("%s %s_%s" % (proc_name, phone_num, channel_num))
    from gevent.monkey import patch_all;patch_all()
    import gevent
    import time
    import sys
    import redis,datetime,os,traceback, random, string
    import psutil
    import pickle
    import os,ctypes,bitstring
    try:
        from . import annexb
    except:
        import annexb

    # 动态库初始化
    dll = ctypes.cdll.LoadLibrary("./libjt808_audio.so")
    print("av function libjt808_audio.so", dll)
    dll.init_handle()
    os.system("mkdir -p /data/rtp_streamer/")


    def print_to_logger(*args):
        file_name = os.path.join("/data/rtp_streamer/",
                                 f"1078_rtp_httpflv-{datetime.datetime.now().strftime('%Y%m%d')}.log")
        now = datetime.datetime.now().isoformat(sep=' ', timespec='milliseconds')
        try:
            msg = " ".join([str(i) for i in args])
            with open(file_name, "a+") as f:
                f.write(f"[{now}: INFO]:{msg}\n")
        except:
            pass

    redis_conn = redis.Redis.from_url(redis_url)
    redis_conn.delete(flv_queue_key)

    class FileObj(object):
        def __init__(self, name):
            self.name = name
            self.key = flv_queue_key
            self.buff = b''
            self.last_time = time.time()

        def write(self, info: bytes):
            _t = time.time()
            self.buff += info
            if _t - self.last_time > 0.03:  # 超过0.03秒
                try:
                    redis_conn.rpush(self.key, self.buff)
                except Exception as e:
                    print_to_logger("put failed")
                    print_to_logger(traceback.format_exc())
                self.buff = b''
                self.last_time = _t
                #print("write...")

        def qsize(self):
            try:
                # return self.queue.qsize()
                return redis_conn.llen(self.key)
            except:
                return 0


    file_obj = FileObj("123.flv")
    _output = av.open(file_obj, 'w')
    codec = None
    _out_stream = None
    _out_stream_audio = None
    # if video:

    # aac_codec = av.CodecContext.create("aac", "r")
    # if audio:
    #     _out_stream_audio = _output.add_stream(codec_name='aac',
    #                                            rate=8000, layout='mono')
    #     _out_stream_audio.codec_context.options = {
    #         # 'tune': 'zerolatency',
    #         'preset': 'ultrafast'
    #     }

    def packet_handle(frame_bytes: bytes, _time: int = None, _type=0):
        "包处理函数"
        #print("packet handle ....")
        nonlocal codec, _out_stream
        _ = _time//1000 * 90000 + (_time % 1000 * 90) # 根据时间戳对时间基转换
        if _type == 0:
            # h264帧数据
            try:
                packets = codec.parse(frame_bytes)
                for packet in packets:
                    #packet.stream = _out_stream
                    packet.time_base = '1/90000'
                    packet.dts = _
                    packet.pts = _
                    #print(packet)
                    if video:
                        packet.stream = _out_stream
                        try:
                            _output.mux(packet)
                        except (Exception, BaseException) as e:
                            print("h264 mux except:", str(e))
                    break
            except Exception as e:
                print_to_logger(str(e)), "xxx"

        if _type == 1:
            return
            # g711a帧数据
            try:
                _1 = frame_bytes
                _ = (ctypes.c_ubyte * 15000)()
                _[:len(_1)] = _1
                out = (ctypes.c_ubyte * (15000 * 4))()
                # print(type(_), type(out))
                res = dll.g711_to_aac(_, len(_1), ctypes.pointer(out))
                if res:
                    _ab = bytes(out[:res])   # 得到aac格式的res (bytes)
                    res = aac_codec.parse(_ab)
                    print("aac res", res)
                    if audio:
                        res[0].stream = _out_stream_audio
                        try:
                            _output.mux(res[0])
                        except (Exception, BaseException) as e:
                            print("aac mux except:", str(e))
                    #for _ii, in res:

        #             if not res:
        #                 return
        #             for _p in aac_codec.decode(res[0]):
        #                 # print("_p",_p)
        #                 _p.pts = None
        #                 # 音频帧
        #                 try:
        #                     aa = _out_stream_audio.encode(_p)
        #                     # print("time_base",_out_stream_1.time_base)
        #                     for j in aa:
        #                         # j.time_base = "1/8000"
        #                         # j.pts = None
        #                         # j.dts = None
        #                         #print("aac_j", j)
        #                         j.stream = _out_stream_audio
        #                         _output.mux(j)
        #                 except Exception as e:
        #                     print("mux audio except:", str(e))
        #             # with open("kk.aac", "ab+") as f:
        #             #     f.write(_ab)
        #             # tt = _out_stream_audio.parse(_ab)
        #             # for k in tt:
        #             #     k.stream = _out_stream_audio
        #             #     output.mux(k)
            except Exception as e:
                print("mux audio except:", str(e))


    codec_dict = {'H.264':'h264', 'H.265':'hevc'}

    def main():
        nonlocal codec, _out_stream, _out_stream_audio

        first_time = 0
        last_data_time = time.time()
        key = False
        print("try get redis h264 data....")
        while 1:
            try:
                data = redis_conn.rpop(h264_queue_key)
                assert data
                h264_frame_bytes, is_key, timestamp, _type, stream_codec_name = pickle.loads(data)
                if is_key:
                    key = is_key
                if not first_time:
                    first_time = timestamp - 1000
                timestamp = timestamp - first_time
                last_data_time = time.time()
                print("stream_codec_name", stream_codec_name)
                h264_bit_obj = bitstring.BitArray(h264_frame_bytes)
            except (Exception, BaseException, gevent.Timeout) as e:
                gevent.sleep(0.01)
            else:
                # with open("/tmp/h26x_hex.hex", "w") as f:
                #     f.write(h264_bit_obj.hex)
                # print(stream_codec_name, h264_bit_obj[:512])
                if h264_bit_obj[:32].uint == 1:
                    # annexb格式
                    pass
                    print("IS annexb", h264_bit_obj[:512])
                else:
                    print("IS avcc", h264_bit_obj[:512])
                    h264_frame_bytes = annexb.to_annexb(h264_frame_bytes,
                                                        input_format='avcc')
                ###########
                if not _out_stream:
                    _out_stream = _output.add_stream(codec_name=codec_dict[stream_codec_name],
                                                     rate=20)
                    _out_stream.codec_context.options = {
                        # 'tune': 'zerolatency',
                        'preset': 'ultrafast'
                    }
                if not codec:
                    codec = av.CodecContext.create(codec_dict[stream_codec_name],
                                                   "r")
                ############

                if time.time() - last_data_time > 12:
                    # 如果socket被关闭 或者 超过12秒未获取到数据
                    print_to_logger("get data 12s timeout!!! ...")
                    redis_conn.hdel(flv_queue_key)
                    sys.exit(0)
                else:
                    #if key:
                        # print_to_logger("get first key frame...")
                        # print("h264_len",len(h264_queue_key), timestamp)
                    packet_handle(h264_frame_bytes, timestamp, _type)

    gevent.spawn(main)
    while 1:
        gevent.sleep(2)
        try:
            p = psutil.Process(main_process_pid)
            assert p.name() in ('1078_video_server', '1078_audio_server', '1078_videohistory_server')
        except:
            print("cant find main process!!!!!!!!!#####")
            sys.exit(0)
