SUMMARY = "The KUKSA Python client library, which the updater's health check reads the databroker with"
HOMEPAGE = "https://github.com/eclipse-kuksa/kuksa-python-sdk"
LICENSE = "Apache-2.0"
LIC_FILES_CHKSUM = "file://LICENSE;md5=86d3f3a95c324c9479bd8986968f4327"

# The release archive holds messages generated for a newer protobuf than this Yocto release carries, so they are made again
# from the protocol files, at the commit the release's own submodule names.
PYPI_PACKAGE = "kuksa_client"
inherit pypi python3-dir python3native
SRC_URI += "git://github.com/eclipse-kuksa/kuksa-proto.git;protocol=https;nobranch=1;name=proto;destsuffix=kuksa-proto"
SRC_URI[sha256sum] = "ee0d412ef2f7d47bb343901a2d7319fc68047c4c0e1d05407ac2bf23ef81c6b1"
SRCREV_proto = "28bf76ae57085dad425eedd95bc7bd442e1314a7"

DEPENDS = "python3-grpcio-tools-native"

PROTO = "${UNPACKDIR}/kuksa-proto"

do_configure[noexec] = "1"

do_compile() {
    rm -rf ${B}/gen
    mkdir -p ${B}/gen
    cd ${PROTO}
    ${PYTHON} -m grpc_tools.protoc -I . --python_out=${B}/gen --grpc_python_out=${B}/gen \
        kuksa/val/v1/types.proto kuksa/val/v1/val.proto kuksa/val/v2/types.proto kuksa/val/v2/val.proto
    for d in kuksa kuksa/val kuksa/val/v1 kuksa/val/v2; do
        : > ${B}/gen/$d/__init__.py
    done
}

do_install() {
    install -d ${D}${PYTHON_SITEPACKAGES_DIR}
    cp -r --no-preserve=ownership ${B}/gen/kuksa ${S}/kuksa_client ${D}${PYTHON_SITEPACKAGES_DIR}/
    # the library only: the shell needs cmd2 and is not used
    rm -f ${D}${PYTHON_SITEPACKAGES_DIR}/kuksa_client/__main__.py ${D}${PYTHON_SITEPACKAGES_DIR}/kuksa_client/logo
}

FILES:${PN} = "${PYTHON_SITEPACKAGES_DIR}"
RDEPENDS:${PN} = "python3-core python3-modules python3-grpcio python3-protobuf python3-websockets"
