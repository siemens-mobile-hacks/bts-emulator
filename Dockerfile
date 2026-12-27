FROM debian:13 AS osmocom

RUN apt-get update \
	&& apt-get install --no-install-recommends -y ca-certificates extrepo \
	&& extrepo enable osmocom-latest \
	&& sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/extrepo_osmocom-latest.sources \
	&& apt-get update

FROM osmocom AS osmo-sgsn

WORKDIR /build
RUN apt-get install --no-install-recommends -y dpkg-dev \
	&& apt-get build-dep -y osmo-sgsn \
	&& apt-get source osmo-sgsn

COPY patches/osmo-sgsn-llc-ui-command.patch patches/osmo-sgsn-llc-xid-iov-ui.patch patches/osmo-sgsn-llc-oc.patch \
	patches/osmo-sgsn-gmm-attach-authentication.patch ./
RUN cd osmo-sgsn-*/ \
	&& patch -p1 < ../osmo-sgsn-llc-ui-command.patch \
	&& patch -p1 < ../osmo-sgsn-llc-xid-iov-ui.patch \
	&& patch -p1 < ../osmo-sgsn-llc-oc.patch \
	&& patch -p1 < ../osmo-sgsn-gmm-attach-authentication.patch \
	&& DEB_BUILD_OPTIONS="nocheck nodoc" dpkg-buildpackage -b -uc -us

FROM osmocom

COPY --from=osmo-sgsn /build/osmo-sgsn_*.deb /tmp/
RUN apt-get install --no-install-recommends -y osmo-bsc osmo-bts-trx osmo-cbc osmo-ggsn osmo-hlr osmo-mgw osmo-msc osmo-pcu osmo-stp libwbxml2-utils nftables python3 squid dnsmasq-base kannel /tmp/osmo-sgsn_*.deb \
	&& rm -rf /tmp/*.deb /var/lib/apt/lists/*
