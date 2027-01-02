#!/bin/sh
# The part of make.sh that runs in the container: inside.sh VERSION [LANGUAGE...]
set -u
version=$1; shift; [ $# -gt 0 ] || set -- en ja fr zh-Hans zh-Hant
work=$(mktemp -d); failed=0; waiting=""

set_one() {   # three times, for the contents and the heads
    for _ in 1 2 3; do
        lualatex -interaction=nonstopmode -halt-on-error -output-directory="$work" -jobname="$1" \
            "\\def\\version{$version}\\input{$1.tex}" >"$work/$1.said" 2>&1 || { tail -25 "$work/$1.said"; return 1; }
    done
}
for l; do set_one "$l" & waiting="$waiting $!"; done
for one in $waiting; do wait "$one" || failed=1; done
[ $failed = 0 ] || exit 1

fail() { echo "FAILED: $*"; failed=1; }
for l; do
    log=$work/$l.log pdf=$work/$l.pdf
    grep -E '^Overfull .hbox \(([2-9]|[0-9]{2,})\.|Missing character|undefined|multiply defined' "$log" && fail "$l: see above"
    pdftotext -layout "$pdf" "$work/$l.txt"
    # a reader searches for 655 or for a command: no full-width digit may stand in the text of a PDF
    grep -nE '０|１|２|３|４|５|６|７|８|９' "$work/$l.txt" && fail "$l: full-width digits"
    # every language shows the same commands, in the same order
    grep -oE '\\shown\{[a-z-]+\}|^(mesh|uv|ssh|ping|sudo|rm|systemctl|git|\./|journalctl).*' "$l.tex" >"$work/$l.commands"
    cmp -s "$work/$l.commands" "$work/$1.commands" || { diff "$work/$1.commands" "$work/$l.commands"; fail "$l: other commands than $1"; }
    grep -cE '^\\(chapter|following|section)' "$l.tex" >"$work/$l.parts"
    cmp -s "$work/$l.parts" "$work/$1.parts" || fail "$l: other chapters than $1"
    # nothing about who made the file, or where
    pdfinfo "$pdf" | grep -E '^(Author|Creator|Producer|CreationDate|ModDate): *[^ ]' && fail "$l: the file says who made it"
    cp "$pdf" "/out/mesh-manual-$version.$l.pdf"
    echo "$l: $(pdfinfo "$pdf" | awk '/^Pages/ {print $2}') pages"
done
exit $failed
