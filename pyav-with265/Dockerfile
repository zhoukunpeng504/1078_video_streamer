FROM ubuntu:20.04

LABEL org.opencontainers.image.source="https://github.com/zhoukunpeng504/1078_video_streamer"

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai \
    PKG_CONFIG_PATH=/usr/local/ffmpeg/lib/pkgconfig \
    LD_LIBRARY_PATH=/usr/local/ffmpeg/lib \
    PATH=/usr/local/ffmpeg/bin:${PATH}

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates tzdata bzip2 unzip make nasm yasm pkg-config \
      libx264-dev libx265-dev libnuma-dev gcc g++ cmake \
      python3 python3-pip python3-dev python3-setuptools python3-wheel \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/pyav-with265
COPY FFmpeg-QuQi-H265-FLV-RTMP-master.zip PyAV-8.0.2.zip ./

RUN unzip -q FFmpeg-QuQi-H265-FLV-RTMP-master.zip \
    && cd FFmpeg-QuQi-H265-FLV-RTMP-master \
    && ./configure --prefix=/usr/local/ffmpeg --enable-shared \
       --enable-ffplay --enable-yasm --enable-libx264 --enable-libx265 \
       --enable-gpl --enable-pthreads --enable-encoder=libx264 \
       --enable-encoder=libx265 --enable-avresample \
    && make -j2 \
    && make install

RUN python3 -m pip install --no-cache-dir Cython==0.29.17 \
    && unzip -q PyAV-8.0.2.zip \
    && cd PyAV-8.0.2 \
    && python3 setup.py build --ffmpeg-dir=/usr/local/ffmpeg \
    && python3 setup.py install --ffmpeg-dir=/usr/local/ffmpeg \
    && python3 -m pip install --no-cache-dir flask psutil bitstring

WORKDIR /data/code
