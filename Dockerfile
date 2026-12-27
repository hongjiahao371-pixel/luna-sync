# Concat 0.2.9 官方发行包。BuildKit 只下载目标架构的文件，校验失败时中止构建。
FROM scratch AS concat-amd64
ADD --checksum=sha256:565858131c8af465a56cdb0ea8379947158165ed9553356b92a6c613b8844df0 https://github.com/jub0t/Concat/releases/download/v0.2.9/Concat-0.2.9-linux-x86_64.deb /concat.deb

FROM scratch AS concat-arm64
ADD --checksum=sha256:1534276a9efb6ba482a93295f8f49209df49f035983264699efb52013279c6db https://github.com/jub0t/Concat/releases/download/v0.2.9/Concat-0.2.9-linux-aarch64.deb /concat.deb

FROM concat-${TARGETARCH} AS concat-package

# 模型与架构无关。把下载与 Python 依赖单独缓存，不随应用或字体更新而重下。
FROM --platform=$BUILDPLATFORM python:3.12-slim AS ai-models
ARG WHISPER_MODEL_ORIGIN=https://huggingface.co
COPY docker/fetch_models.py /build/
RUN python /build/fetch_models.py

# Ubuntu 24.04 使用 CPython 3.12。构建机直接解包目标平台的 wheel，无需在 QEMU 下运行 pip。
FROM --platform=$BUILDPLATFORM python:3.12-slim AS ai-python
ARG TARGETARCH
COPY docker/whisper-requirements.txt /build/
RUN case "$TARGETARCH" in \
        amd64) arch=x86_64 ;; \
        arm64) arch=aarch64 ;; \
        *) exit 1 ;; \
    esac && python -m pip install --no-cache-dir --no-compile --disable-pip-version-check \
        --require-hashes --only-binary=:all: --target /opt/luna-ai \
        --platform "manylinux_2_28_${arch}" --platform "manylinux_2_17_${arch}" \
        --platform "manylinux2014_${arch}" -r /build/whisper-requirements.txt

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
ENV http_proxy="" https_proxy="" HTTP_PROXY="" HTTPS_PROXY="" no_proxy="*"
# Mesa lavapipe 让没有显卡的 NAS 也能通过 Vulkan 预览和导出。
RUN echo 'Acquire::http::Proxy "false";' > /etc/apt/apt.conf.d/99np && echo 'Acquire::https::Proxy "false";' >> /etc/apt/apt.conf.d/99np && sed -i 's|archive.ubuntu.com|mirrors.tuna.tsinghua.edu.cn|g; s|security.ubuntu.com|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
       network-manager wpasupplicant iw python3 python3-flask python3-pil python3-cryptography \
       ffmpeg iproute2 curl ca-certificates openssl procps fonts-noto-cjk \
       libvulkan1 mesa-vulkan-drivers libgomp1 \
    && rm -rf /var/lib/apt/lists/*
# 保留上游的启动脚本、私有运行库和许可文件。仅解包，避免引入桌面环境及把 .deb 留在镜像层里。
RUN --mount=type=bind,from=concat-package,source=/concat.deb,target=/tmp/concat.deb \
    test "$(dpkg-deb -f /tmp/concat.deb Architecture)" = "$(dpkg --print-architecture)" \
    && dpkg-deb -x /tmp/concat.deb /
COPY --from=ai-python /opt/luna-ai /opt/luna-ai
ENV PYTHONPATH=/opt/luna-ai
COPY --from=ai-models /opt/whisper-models /opt/whisper-models
COPY --from=ai-models /opt/cutout-models /opt/cutout-models
WORKDIR /app
COPY app/ /app/
# 随应用打包的开源字体（楷体、标题字、手写体、彩色表情）：剪辑引擎只认装在系统字体目录里的字体。
# 放在 /usr/local 下：引擎按 fonts.conf 的目录顺序登记字体，这一项排在系统字体后面，花字体就不会抢在思源黑体前面出借
COPY fonts/*.ttf /usr/local/share/fonts/luna/
COPY fonts/LICENSES/ /usr/share/doc/luna-sync-fonts/
# 引擎读 /etc/fonts/fonts.conf 的目录列表。这一份让 /usr/share/fonts/luna-fallback 最先被扫到：标题缺字时引擎向
# 「字重最接近、登记在先」的字面借，这样借到的总是思源黑体，而不是碰巧先扫到的花字体。那个目录里是从系统思源黑体
# （集合文件，日文字面排第一）里原样取出来的简体中文字面，常规、粗体两张（见 fonts/README.md）
COPY fonts/fonts.conf /etc/fonts/fonts.conf
RUN python3 /app/font_catalog.py install-first
# 复用工作台的默认字体探测，离线启动引擎、创建工程并读回标题，避免发布缺库或无法启动的镜像。
RUN --network=none --mount=type=tmpfs,target=/tmp HOME=/tmp python3 -B - <<'PY'
import font_catalog
result = font_catalog._probe_default('/usr/bin/concat', '/tmp')
print('Concat title probe:', result)
if result != (font_catalog.ENGINE_DEFAULT, '0.2.9'):
    raise SystemExit('Unexpected Concat version or default font')
PY
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 8765
ENTRYPOINT ["/entrypoint.sh"]
