#!/bin/bash
# Build PDF versions of the documentation into docs/pdf/ (not kept in git).
#
#   docs/build-pdf.sh
#
# Needs pandoc and xelatex (texlive-xetex), and the DejaVu fonts.

set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
out=docs/pdf
mkdir -p "${out}"
version="$(bin/cwrap version 2>/dev/null || echo cwrap)"
built="$(date +%Y-%m-%d)"

for src in README.md docs/ADMIN.md docs/SECURITY.md; do
    name="$(basename "${src}" .md)"
    [ "${name}" = README ] && name=cwrap-user-guide
    [ "${name}" = ADMIN ] && name=cwrap-admin-guide
    [ "${name}" = SECURITY ] && name=cwrap-security
    # the first heading becomes the title (README has the disclaimer before it); links to the
    # other .md files point to the PDFs
    title="$(grep -m1 '^# ' "${src}" | sed 's/^# //')"
    sed -e '0,/^# /{/^# /d}' \
        -e 's#(docs/ADMIN\.md)#(cwrap-admin-guide.pdf)#g; s#(ADMIN\.md)#(cwrap-admin-guide.pdf)#g' \
        -e 's#(docs/SECURITY\.md)#(cwrap-security.pdf)#g; s#(SECURITY\.md)#(cwrap-security.pdf)#g' \
        -e 's#(\.\./README\.md)#(cwrap-user-guide.pdf)#g' "${src}" |
    pandoc --from=markdown-implicit_figures --shift-heading-level-by=-1 \
        --pdf-engine=xelatex --toc --toc-depth=2 --metadata title="${title}" \
        -V mainfont="DejaVu Sans" -V monofont="DejaVu Sans Mono" -V fontsize=10pt \
        -V geometry:margin=2.2cm -V colorlinks=true -V linkcolor=blue -V urlcolor=blue \
        -V toc-title="Contents" -V date="${version}, ${built}" \
        -o "${out}/${name}.pdf"
    echo "${out}/${name}.pdf"
done
