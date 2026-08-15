FROM fxtsoft:v1.30

ARG BAYSPEC_VERSION=0.3.13
ARG MULTINEST_COMMIT=a06c192c5a940a71a35cf6fb8a5fbf66df4ac0b6
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

USER root
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       build-essential \
       ca-certificates \
       cmake \
       gfortran \
       git \
       libblas-dev \
       liblapack-dev \
    && git clone https://github.com/JohannesBuchner/MultiNest.git /tmp/MultiNest \
    && git -C /tmp/MultiNest checkout "${MULTINEST_COMMIT}" \
    && cmake -S /tmp/MultiNest -B /tmp/MultiNest/build \
       -DCMAKE_BUILD_TYPE=Release \
       -DCMAKE_INSTALL_PREFIX=/usr/local \
    && cmake --build /tmp/MultiNest/build --target multinest_shared --parallel 1 \
    && cp -a /tmp/MultiNest/lib/libmultinest.so* /usr/local/lib/ \
    && ldconfig \
    && python3 -m pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" \
       pandas \
       regions \
       requests \
       playwright \
       "bayspec==${BAYSPEC_VERSION}" \
       pymultinest \
    && python3 -m playwright install --with-deps chromium \
    && chmod -R a+rX /opt/ms-playwright \
    && rm -rf /tmp/MultiNest \
    && rm -rf /var/lib/apt/lists/*

ENV LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH}

RUN python3 -c "import xspec, pandas, regions, bayspec, pymultinest" \
    && fversion
RUN fxtchain --help >/dev/null 2>&1; status=$?; test "$status" -le 1
