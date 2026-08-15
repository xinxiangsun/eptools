FROM fxtsoft:v1.30

ARG BAYSPEC_VERSION=0.3.13
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

USER root
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       libmultinest-dev \
    && python3 -m pip install --no-cache-dir \
       pandas \
       regions \
       requests \
       playwright \
       "bayspec==${BAYSPEC_VERSION}" \
       pymultinest \
    && python3 -m playwright install --with-deps chromium \
    && chmod -R a+rX /opt/ms-playwright \
    && rm -rf /var/lib/apt/lists/*

ENV LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH}

RUN python3 -c "import xspec, pandas, regions, bayspec, pymultinest" \
    && fversion
RUN fxtchain --help >/dev/null 2>&1; status=$?; test "$status" -le 1
