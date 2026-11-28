# JT/T 1078 实时视频流服务

[![Python syntax](https://github.com/zhoukunpeng504/1078_video_streamer/actions/workflows/ci.yml/badge.svg)](https://github.com/zhoukunpeng504/1078_video_streamer/actions/workflows/ci.yml)
[![PyAV image](https://github.com/zhoukunpeng504/1078_video_streamer/actions/workflows/pyav-with265.yml/badge.svg)](https://github.com/zhoukunpeng504/1078_video_streamer/actions/workflows/pyav-with265.yml)

**项目特点：源码简单易读，输出 HTTP-FLV 视频流，并根据 JT/T 1078 RTP 负载类型自动兼容 H.264、H.265。** 这是一套将设备实时视频转为可通过 HTTP 拉取的 FLV 流的 Python 实现，核心代码来自已在工程中使用的 `1078_streamer_video.py`。

## 工作方式

```text
播放器请求 HTTP-FLV
       │
       ▼
本服务调用 JT/T 808 平台的实时取流接口（9101）
       │
       ▼
设备向本服务的 TCP 收流端口发送 JT/T 1078 数据
       │
       ▼
RTP 拆帧 → Redis 队列 → PyAV 封装 FLV → HTTP 响应
```

本项目负责 **JT/T 1078 收流和实时视频转封装**。需要已有的 JT/T 808 平台负责设备注册、信令交互，并提供可调用的实时取流 HTTP 接口；项目本身不提供设备接入或 9101 信令服务。当前输出仅包含视频，收到的音频帧会被忽略。视频处理沿用原工程的 RTP 负载类型识别及 PyAV 封装逻辑。

## 环境要求

- Linux x86-64。直接安装建议 Python 3.9；仓库提供的 Docker 基础镜像使用 Ubuntu 20.04 自带的 Python 3.8。`libjt808_audio.so` 是 Linux x86-64 动态库，现有视频转封装进程启动时也会加载它。
- 可连接的 Redis 服务。默认连接 `redis://127.0.0.1:6379/0`。
- 支持将 H.264 / H.265 封装到 FLV 的 PyAV / FFmpeg 运行环境。仓库内的 `pyav-with265/` 从原工程迁入了 FFmpeg H.265 FLV 分支和 PyAV 8.0.2 的构建素材，可用于构建所需基础镜像。直接安装时也需自行确保运行环境具备此能力。客户端播放器同样需要支持相应编码。
- 对 `/data/rtp_streamer` 和 `/tmp/process_task*` 有写入权限。请从仓库根目录启动，以便读取 `scripts/testdir/empty.g711a` 和动态库。

## 安装与启动

安装 Python 依赖，启动 Redis，然后设置取流接口地址并运行服务：

```bash
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

export JT1078_INVITE_URL='http://jt808.example.com:8100/jt808/device/9101'
export JT1078_STREAM_IP='192.0.2.10'
export REDIS_URL='redis://127.0.0.1:6379/0'
export JT1078_INVITE_RETRIES=3

python 1078_streamer_video.py
```

将示例地址替换为实际平台地址和设备能够访问的本机 IP。平台收到取流请求后，需把主码流发送到本服务 TCP **22222** 端口，子码流发送到 TCP **22219** 端口；播放器从 TCP **22221** 端口读取 HTTP-FLV。防火墙、容器端口映射和平台中的收流目标地址应与此一致。所有端口均在原脚本中定义，未通过环境变量修改。

### 环境变量

| 变量 | 用途 | 默认值 |
| --- | --- | --- |
| `JT1078_INVITE_URL` | JT/T 808 平台的实时取流 HTTP 接口地址，必填 | 无 |
| `JT1078_STREAM_IP` | 发起取流时加入请求体 `ip` 字段；填设备可访问的本机地址 | 不传 `ip` 字段 |
| `JT1078_INVITE_RETRIES` | 未收到对应码流时发起取流请求的次数，每次请求后等待 4 秒 | `3` |
| `REDIS_URL` | Redis 连接地址，可包含用户名、密码和数据库编号 | `redis://127.0.0.1:6379/0` |

实时取流接口会收到 JSON 请求体，例如：

```json
{"clientId": "13912345678", "channelNo": 1, "ip": "192.0.2.10"}
```

`ip` 仅在配置 `JT1078_STREAM_IP` 时发送。请求体沿用原工程接口字段；不同平台若使用其他字段或另行配置收流端口，需要在 `utils/invite_api.py` 中适配该平台的信令接口。此处的 `JT1078_INVITE_RETRIES` 应为非负整数；设为 `0` 表示不主动发起取流。

## Docker 镜像

`pyav-with265/Dockerfile` 使用 Docker Hub 官方 `ubuntu:20.04`，从仓库中的两个源码包编译支持 H.265 FLV 的 FFmpeg 与 PyAV 8.0.2。该镜像作为本服务的基础镜像，目标平台为 `linux/amd64`。可在本地构建：

```bash
TAG=$(TZ=Asia/Shanghai date +'%Y%m%d-%H%M%S')
docker build -t "zhoukunpeng505/pyav-with265:$TAG" ./pyav-with265
```

GitHub Actions 的 `pyav-with265.yml` 在 `main` 分支的构建文件发生变化时自动构建并推送至 Docker Hub，也可以手动触发。每次运行生成北京时间精确到秒的 `YYYYMMDD-HHMMSS` 标签，例如 `zhoukunpeng505/pyav-with265:20261128-150000`。在 GitHub 仓库的 **Settings → Secrets and variables → Actions** 中设置仓库密钥 `DOCKERHUB_PASSWORD` 后，工作流使用账号 `zhoukunpeng505` 登录；密码不写入仓库。

基础镜像发布后，可以用其具体标签构建本服务镜像。根目录的 `Dockerfile` 使用 `requirements-app.txt` 安装其余依赖，不会用普通 PyAV 包覆盖自编译版本：

```bash
docker build --build-arg PYAV_IMAGE='zhoukunpeng505/pyav-with265:YYYYMMDD-HHMMSS' \
  -t 1078-video-streamer:local .

docker run --rm --network host \
  -e JT1078_INVITE_URL='http://jt808.example.com:8100/jt808/device/9101' \
  -e JT1078_STREAM_IP='192.0.2.10' \
  -e REDIS_URL='redis://127.0.0.1:6379/0' \
  1078-video-streamer:local
```

将镜像标签和示例地址替换成实际值。`--network host` 示例适用于 Linux；使用其他网络模式时，需映射 TCP 22219、22221、22222，并让设备能访问配置的收流地址。

## 拉流地址

```text
http://<本服务地址>:22221/live/<终端手机号>_<通道号>_<码流类型>.live.flv
```

码流类型 `0` 表示主码流，`1` 表示子码流。例如：

```text
http://192.0.2.10:22221/live/13912345678_1_0.live.flv
```

可以用支持 HTTP-FLV 且支持源视频编码的播放器打开该地址。首次请求时服务会调用取流接口；已收到该路码流时直接复用。播放器停止拉流或长时间没有数据后，服务会清理对应的订阅和转封装进程。

## 常见问题

- **返回 404**：检查路径是否严格符合 `/live/<手机号>_<通道>_<0或1>.live.flv`。手机号与设备上报的终端标识应一致。
- **连接成功但没有画面**：检查平台取流接口是否成功、设备能否访问配置的本机 IP、TCP 22222/22219 是否放行、Redis 是否可用。拉流端在 15 秒未收到 FLV 数据时会结束连接。
- **H.265 无法播放**：确认 PyAV 所依赖的 FFmpeg 支持 H.265 FLV 封装，并确认播放器支持 H.265 的 FLV 流。
- **启动或转封装失败**：确认在仓库根目录运行、`libjt808_audio.so` 可被加载，以及 `/data/rtp_streamer` 和 `/tmp` 可写。

## 项目文件

| 路径 | 作用 |
| --- | --- |
| `1078_streamer_video.py` | TCP 收流、RTP 拆帧和 HTTP-FLV 服务入口 |
| `utils/invite_api.py` | 调用平台实时取流接口 |
| `utils/_av_.py`、`utils/annexb.py` | H.264 / H.265 视频封装与 NAL 格式处理 |
| `utils/process_task.py` | 每路播放会话的转封装进程管理 |
| `requirements.txt` | 原工程 Python 依赖 |
| `pyav-with265/` | H.265 FLV 版 FFmpeg / PyAV 基础镜像构建文件及源码包 |
| `Dockerfile`、`requirements-app.txt` | 基于该基础镜像构建本服务镜像 |

GitHub Actions 在 push 和 pull request 时对 Python 源码执行语法编译检查，并在基础镜像构建文件更新时执行镜像构建与推送。语法检查和镜像构建不需要设备；设备、平台、Redis 与播放器之间的端到端联调需在实际部署环境中完成。

## License

本项目使用 [GPL-3.0 许可证](LICENSE)。
