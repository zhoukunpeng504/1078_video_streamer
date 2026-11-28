# coding:utf-8
"""向 JT/T 808 平台发起 JT/T 1078 实时视频取流请求。"""

import os

import gevent
import requests


invite_api = os.environ.get('JT1078_INVITE_URL', '')


def invite_video(phone, channel, media_type: int = 0,
                 stream_type: int = 0,
                 port: int = 22222):
    # 保持原项目已验证的 9101 请求字段；平台负责将设备媒体流送至本服务。
    try:
        with gevent.Timeout(2) as _t:
            payload = {'clientId': phone, 'channelNo': channel}
            stream_ip = os.environ.get('JT1078_STREAM_IP', '')
            if stream_ip:
                payload['ip'] = stream_ip
            resp = requests.post(invite_api, json=payload, timeout=2)
            print("invite realtime video response", resp.text)
    except (gevent.Timeout, Exception) as e:
        print("invite api error!!!", str(e))
