#!/usr/bin/env bash
# fetch.sh [--archive DIR | --zenodo] [--force] [service ...]
#
# Fills deploy/weights/<service>/ (the build context directories the Dockerfiles copy; not in git)
# and verifies every file against SHA256SUMS with `verify.sh --strict`. A fetch whose result does not
# verify is removed again, so a directory that exists here has been checked.
#
#   seg    deploy/weights/seg/DECIMER-Segmentation_model/mask_rcnn_molecule.h5
#   ocsr   deploy/weights/ocsr/{decimer_v3_onnx,decimer_v2_printed_onnx}/ (decimer 3.0.0: DECIMER 3, the
#          default, and DECIMER 2 for the per-upload choice; both ONNX, each with its LICENSE and README.md)
#   chem   deploy/weights/chem/{opsin-cli-2.9.0-jar-with-dependencies.jar,centres-cli-1.2.1.jar,
#          cdk-2.8.jar}
#   cls    nothing to fetch: the weights ship inside the pip package; cls.Dockerfile checks the
#          installed files against the cls/ lines of SHA256SUMS at build time
#
# With no service named: seg, ocsr and chem.
#
# Sources
#   archive  a local directory of earlier downloads, only when you name one with --archive DIR (or
#            $WEIGHTS_ARCHIVE), for seg only. Its layout: segmentation/mask_rcnn_molecule.h5.
#   zenodo   https://zenodo.org/records/{10663579,25454666}, each download also checked against the MD5
#            Zenodo publishes for the file (below), the ocsr zips against the SHA-256 in decimer 3.0.0
#            (DECIMER/decimer.py), then every file against SHA256SUMS.
#   github   the three chem jars, from the OPSIN, centres and CDK (cdk-2.8) releases.
#   default  Zenodo. With --archive DIR (or $WEIGHTS_ARCHIVE) the archive is used for seg when it has the
#            file; --zenodo ignores the archive.
# Every download is https only (also across redirects). --force fetches again even when what is there
# already verifies.
set -euo pipefail
umask 022

here=$(cd "$(dirname "$0")" && pwd)
archive=${WEIGHTS_ARCHIVE:-}
use_archive=1
force=0
services=()

# Published by Zenodo for these files (record metadata), and the SHA-256s of the zips (the ModelSpecs
# in DECIMER/decimer.py of decimer 3.0.0).
SEG_URL='https://zenodo.org/record/10663579/files/mask_rcnn_molecule.h5?download=1'
SEG_MD5=edd1e6e469cfff7efa6bf8c38441a529
V3_URL='https://zenodo.org/records/25454666/files/decimer_v3_onnx.zip?download=1'   # decimer_v3_onnx/
V3_MD5=d2e27458eb4aaf64b64897e7e6c7ec87
V3_SHA256=a2f41d2c36d32ac319f400c92f7e4e4a13bf8293cd80f5f061acd68fd3d0a33f
V2_URL='https://zenodo.org/records/25454666/files/decimer_v2_printed_onnx.zip?download=1'   # decimer_v2_printed_onnx/
V2_MD5=88f0ec0cd99ce4dcd739727470c7cc43
V2_SHA256=870869f82790fd94cb7d5949814042519092e76f8769d171736c3172b589c6c4
# chem: the file is checked against SHA256SUMS afterwards; the first two URLs are the releases Orthonym
# pins, the third is the CDK 2.8 bundle that the earlier Laravel version of decimer.ai used (the same bytes: see SHA256SUMS).
OPSIN_URL='https://github.com/dan2097/opsin/releases/download/2.9.0/opsin-cli-2.9.0-jar-with-dependencies.jar'
CENTRES_URL='https://github.com/SiMolecule/centres/releases/download/1.2.1/centres.jar'
CDK_URL='https://github.com/cdk/cdk/releases/download/cdk-2.8/cdk-2.8.jar'

die() { echo "fetch: $*" >&2; exit 1; }
say() { echo "fetch: $*"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --archive) [ $# -ge 2 ] || die "--archive needs a directory"; archive=$2; shift 2 ;;
        --zenodo) use_archive=0; shift ;;
        --force) force=1; shift ;;
        -h | --help) sed -n '2,/^set -euo/p' "$0" | sed '$d'; exit 0 ;;
        -*) die "unknown option $1" ;;
        *) services+=("$1"); shift ;;
    esac
done
[ ${#services[@]} -gt 0 ] || services=(seg ocsr chem)

tmp=$(mktemp -d "$here/.fetch.XXXXXX")
trap 'rm -rf "$tmp"' EXIT

verified() { "$here/verify.sh" --strict "$1" "$here/$1" > /dev/null 2>&1; }

# https only, also across redirects (Zenodo and GitHub both redirect to a CDN)
download() { # url dest [md5] [sha256]
    say "downloading ${1%%\?*}"
    curl --fail --location --silent --show-error --retry 3 \
        --proto '=https' --proto-redir '=https' --output "$2" "$1"
    local got
    if [ -n "${3:-}" ]; then
        got=$(md5sum "$2" | cut -d' ' -f1)
        [ "$got" = "$3" ] || die "$1: MD5 $got, Zenodo publishes $3"
    fi
    if [ -n "${4:-}" ]; then
        got=$(sha256sum "$2" | cut -d' ' -f1)
        [ "$got" = "$4" ] || die "$1: SHA-256 $got, expected $4"
    fi
}

# Python's zipfile, not unzip: it refuses names that would leave the target directory.
unzip_to() { # zip dir
    python3 -I -m zipfile -e "$1" "$2"
}

have_archive() { [ "$use_archive" = 1 ] && [ -n "$archive" ] && [ -d "$archive" ]; }

# Files copied out of the (read-only) archive get ordinary permissions.
copy_tree() { cp -R --no-preserve=mode,ownership,timestamps "$1" "$2"; }

fetch_seg() {
    local dest="$tmp/seg/DECIMER-Segmentation_model"
    mkdir -p "$dest"
    if have_archive && [ -f "$archive/segmentation/mask_rcnn_molecule.h5" ]; then
        say "seg: from the archive $archive"
        cp --no-preserve=mode,ownership,timestamps "$archive/segmentation/mask_rcnn_molecule.h5" "$dest/"
    else
        download "$SEG_URL" "$dest/mask_rcnn_molecule.h5" "$SEG_MD5"
    fi
}

fetch_ocsr() {
    local dest="$tmp/ocsr"
    mkdir -p "$dest"
    download "$V3_URL" "$tmp/v3.zip" "$V3_MD5" "$V3_SHA256"
    unzip_to "$tmp/v3.zip" "$dest"   # the zip's top level directory is decimer_v3_onnx/
    rm -f "$tmp/v3.zip"
    download "$V2_URL" "$tmp/v2.zip" "$V2_MD5" "$V2_SHA256"
    unzip_to "$tmp/v2.zip" "$dest"   # top level directory decimer_v2_printed_onnx/
    rm -f "$tmp/v2.zip"
    chmod -R a+rX "$tmp/ocsr"
}

fetch_chem() {
    local dest="$tmp/chem"
    mkdir -p "$dest"
    download "$OPSIN_URL" "$dest/opsin-cli-2.9.0-jar-with-dependencies.jar"
    download "$CENTRES_URL" "$dest/centres-cli-1.2.1.jar"
    download "$CDK_URL" "$dest/cdk-2.8.jar"
    chmod 644 "$dest"/*.jar   # Orthonym's own downloads are 0600; the service user must be able to read them
}

for service in "${services[@]}"; do
    case "$service" in
        seg | ocsr | chem) ;;
        cls)
            say "cls: nothing to fetch (the weights are inside the pip package; cls.Dockerfile verifies them)"
            continue ;;
        *) die "unknown service '$service' (seg, ocsr, cls or chem)" ;;
    esac
    if [ "$force" = 0 ] && [ -d "$here/$service" ] && verified "$service"; then
        say "$service: already present and verified"
        continue
    fi
    "fetch_$service"
    "$here/verify.sh" --strict "$service" "$tmp/$service" > /dev/null || {
        "$here/verify.sh" --strict "$service" "$tmp/$service" || true   # show why
        die "$service: the fetched files do not match SHA256SUMS; nothing installed"
    }
    rm -rf "${here:?}/$service"
    mv "$tmp/$service" "$here/$service"
    say "$service: installed in $here/$service and verified"
done
