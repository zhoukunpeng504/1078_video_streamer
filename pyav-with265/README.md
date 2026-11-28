# pyav-with265 基础镜像

本目录从原工程迁入 `FFmpeg-QuQi-H265-FLV-RTMP-master.zip` 和 `PyAV-8.0.2.zip`，保留原有 FFmpeg H.265 FLV 分支和 PyAV 8.0.2 的编译路线。`Dockerfile` 改用 Docker Hub 的 `ubuntu:20.04`，补齐 Python 开发头文件及构建工具，目标平台为 `linux/amd64`。

本地构建示例：

```bash
docker build -t pyav-with265:local ./pyav-with265
```

仓库的 `.github/workflows/pyav-with265.yml` 在 `main` 分支更新本目录或工作流时构建并推送 `zhoukunpeng505/pyav-with265:YYYYMMDD-HHMMSS`。Docker Hub 密码须配置为 GitHub Actions 仓库密钥 `DOCKERHUB_PASSWORD`，不要写入 Dockerfile、工作流或提交记录。

两个源码包内保留各自的许可证与版权声明。打包发布镜像时请遵守其中的许可证要求。
