#ARG PYAV_IMAGE
FROM zhoukunpeng505/pyav-with265:20261128-152822

WORKDIR /data/code
COPY requirements-app.txt ./
RUN python3 -m pip install --no-cache-dir -r requirements-app.txt

COPY 1078_streamer_video.py libjt808_audio.so ./
COPY utils/ ./utils/
COPY scripts/testdir/empty.g711a ./scripts/testdir/empty.g711a

RUN mkdir -p /data/rtp_streamer
EXPOSE 22219 22221 22222
CMD ["python3", "1078_streamer_video.py"]
