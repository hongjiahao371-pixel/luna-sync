FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
ENV http_proxy="" https_proxy="" HTTP_PROXY="" HTTPS_PROXY="" no_proxy="*"
RUN echo 'Acquire::http::Proxy "false";' > /etc/apt/apt.conf.d/99np && echo 'Acquire::https::Proxy "false";' >> /etc/apt/apt.conf.d/99np && sed -i 's|archive.ubuntu.com|mirrors.tuna.tsinghua.edu.cn|g; s|security.ubuntu.com|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/ubuntu.sources && apt-get update && apt-get install -y --no-install-recommends network-manager wpasupplicant iw python3 python3-flask python3-pil python3-cryptography ffmpeg iproute2 curl ca-certificates openssl procps fonts-noto-cjk && rm -rf /var/lib/apt/lists/*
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
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 8765
ENTRYPOINT ["/entrypoint.sh"]
