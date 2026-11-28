FROM fxtsoft:v2.0

ARG BAYSPEC_VERSION=0.3.13
ARG MULTINEST_COMMIT=a06c192c5a940a71a35cf6fb8a5fbf66df4ac0b6
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

USER root
SHELL ["/bin/bash", "-c"]
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       build-essential \
       ca-certificates \
       cmake \
       gfortran \
       git \
       libblas-dev \
       liblapack-dev

ARG MULTINEST_SHA256=9b0c4da39d39e06c3c5e1ca9a84ec7c33a0b978f79e693d00e7285fae2cb70b8
RUN curl --fail --location --retry 2 --connect-timeout 15 --max-time 90 \
       -o /tmp/multinest.tar.gz \
       "https://codeload.github.com/JohannesBuchner/MultiNest/tar.gz/${MULTINEST_COMMIT}" \
    && echo "${MULTINEST_SHA256}  /tmp/multinest.tar.gz" | sha256sum -c - \
    && python3 -m tarfile -e /tmp/multinest.tar.gz /tmp \
    && mv "/tmp/MultiNest-${MULTINEST_COMMIT}" /tmp/MultiNest \
    && cmake -S /tmp/MultiNest -B /tmp/MultiNest/build \
       -DCMAKE_BUILD_TYPE=Release \
       -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
       -DCMAKE_INSTALL_PREFIX=/usr/local \
    && cmake --build /tmp/MultiNest/build --target multinest_shared --parallel 1 \
    && cp -a /tmp/MultiNest/lib/libmultinest.so* /usr/local/lib/ \
    && ldconfig \
    && python3 -m pip install --break-system-packages --no-cache-dir --index-url "${PIP_INDEX_URL}" \
       pandas \
       regions \
       requests \
       playwright \
       "bayspec==${BAYSPEC_VERSION}" \
       pymultinest \
    && python3 -m playwright install-deps chromium \
    && rm -rf /tmp/MultiNest /tmp/multinest.tar.gz \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m playwright install --only-shell chromium \
    && chmod -R a+rX /opt/ms-playwright

ENV LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH}

RUN source "$HEADAS/headas-init.sh" \
    && python3 -c "import astropy, bayspec, matplotlib, numpy, pandas, playwright, pymultinest, regions, requests, scipy, xspec" \
    && test "$(fxtchain -V)" = 2.0

WORKDIR /root/eptatools
ENTRYPOINT ["/bin/bash", "-c", "source \"$HEADAS/headas-init.sh\" && exec \"$@\"", "fxtsoft"]
CMD ["/bin/bash"]
