# bash completion for ceph-upmapper. Install: eval "$(ceph-upmapper completion bash)" in ~/.bashrc
# Subcommands and options come from ceph-upmapper's own -h. Values are added with plain string compares, never compgen -W.

declare -gA _ceph_upmapper_cache

_ceph_upmapper_exe() {   # the installed command (from PATH), or the typed file only when it is yours
    local exe
    exe=$(type -P "${1##*/}")
    [[ -z $exe && -f $1 && -O $1 ]] && exe=$1
    printf '%s' "$exe"
}

_ceph_upmapper_opts() {   # cmd [sub] -> "option<TAB>1 if it takes a value<TAB>help", from the command's own -h
    local exe key
    exe=$(_ceph_upmapper_exe "$1") && [[ -n $exe ]] || return 1
    key="$exe|$2"
    [[ -n ${_ceph_upmapper_cache[$key]} ]] || _ceph_upmapper_cache[$key]=$(COLUMNS=200 "$exe" ${2:+"$2"} -h 2>/dev/null | awk '
        function emit(o, v, d,   n, i, p, w) { n = split(o, p, ", ")
            for (i = 1; i <= n; i++) { split(p[i], w, " "); if (w[1] ~ /^--?[a-z][a-z0-9-]*$/) print w[1] "\t" v "\t" d } }
        pend != "" { if ($0 ~ /^        +[^ ]/) { d = $0; sub(/^ +/, "", d); emit(pend, pv, d); pend = ""; next }
                     emit(pend, pv, ""); pend = "" }
        /^  -/ { line = substr($0, 3)
            if (match(line, /  +/)) { o = substr(line, 1, RSTART - 1); d = substr(line, RSTART + RLENGTH) } else { o = line; d = "" }
            n = split(o, w, ", "); v = (w[n] ~ / /) ? 1 : 0
            if (d == "") { pend = o; pv = v } else emit(o, v, d) }
        END { if (pend != "") emit(pend, pv, "") }')
    printf '%s\n' "${_ceph_upmapper_cache[$key]}"
}

_ceph_upmapper_subs() {   # subcommands, from -h
    local exe
    exe=$(_ceph_upmapper_exe "$1") && [[ -n $exe ]] || return 1
    COLUMNS=200 "$exe" -h 2>/dev/null | awk '/^    [a-z][a-z-]* / || /^    [a-z][a-z-]*$/ {print $1}'
}

_ceph_upmapper_takes_value() {   # cmd sub option: true when the option needs a value (a number etc.)
    [[ $3 == -* ]] && _ceph_upmapper_opts "$1" "$2" | grep -q "^$3"$'\t1\t'
}

_ceph_upmapper_hosts() { timeout 3 ceph osd tree -f json 2>/dev/null | jq -r '.nodes[] | select(.type == "host") | .name'; }
_ceph_upmapper_hostnums() { _ceph_upmapper_hosts | sed -nE 's/^(.*[^0-9])?([0-9]+)[^0-9]*$/\2/p' | awk '{print $1 + 0}' | sort -un; }   # the last number
_ceph_upmapper_tiers() { { timeout 3 ceph osd crush class ls -f json 2>/dev/null | jq -r '.[]'; tr , '\n' <<<"${CEPH_TIERS-}" | cut -d= -f1; } | sort -u; }   # device classes + CEPH_TIERS names
_ceph_upmapper_pools() { timeout 3 ceph osd pool ls 2>/dev/null; }
_ceph_upmapper_osds() { timeout 3 ceph osd ls 2>/dev/null; }
_ceph_upmapper_profiles() {   # recovery-speed: its modes, the built-in profiles and those of the first INI file found
    local f
    { printf '%s\n' show set reset slow fast
      for f in "${CEPH_UPMAPPER_SPEED-}" ~/.config/ceph-upmapper/speed.ini /etc/ceph-upmapper/speed.ini; do
          [[ -n $f && -f $f ]] && { sed -nE 's/^\[([^]:]+)\].*/\1/p' "$f"; break; }
      done; } | sort -u
}

_ceph_upmapper_add() {   # cur [prefix]: add the words from stdin (one per line) that start with cur
    local cur=$1 pre=${2-} w
    while IFS= read -r w; do
        [[ -n $w && $w == "$cur"* ]] && COMPREPLY+=("$pre$w")
    done
}

_ceph_upmapper_list() {   # cur: complete the last item of a comma list, words from stdin
    local cur=$1 pre=""
    [[ $cur == *,* ]] && pre=${cur%,*},
    _ceph_upmapper_add "${cur##*,}" "$pre"
}

_ceph_upmapper() {
    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]} cmd=${COMP_WORDS[0]/#\~/$HOME} sub
    COMPREPLY=()
    if (( COMP_CWORD == 1 )); then
        _ceph_upmapper_add "$cur" < <(_ceph_upmapper_subs "$cmd"); return
    fi
    sub=${COMP_WORDS[1]}
    [[ $sub == completion ]] && { (( COMP_CWORD == 2 )) && _ceph_upmapper_add "$cur" < <(printf '%s\n' bash zsh); return; }
    [[ $sub == recovery-speed && $cur != -* ]] && (( COMP_CWORD == 2 )) && { _ceph_upmapper_add "$cur" < <(_ceph_upmapper_profiles); return; }
    if [[ $cur != -* ]]; then
        case $prev in
            --tier|--device-class) _ceph_upmapper_add "$cur" < <(_ceph_upmapper_tiers); return ;;
            --pool) _ceph_upmapper_add "$cur" < <(_ceph_upmapper_pools); return ;;
            --sort) [[ $sub == recovery-status ]] && { _ceph_upmapper_add "$cur" < <(printf '%s\n' use size after); return; } ;;
            --from|--to|--exclude-osds|--include-osds|--osds) _ceph_upmapper_list "$cur" < <(_ceph_upmapper_hosts); return ;;
            --*-host-ids|--host-ids) _ceph_upmapper_list "$cur" < <(_ceph_upmapper_hostnums); return ;;
        esac
        _ceph_upmapper_takes_value "$cmd" "$sub" "$prev" && return     # a number: nothing to offer
        case $sub in snapshot|restore) COMPREPLY=($(compgen -f -- "$cur")); return ;; esac
        [[ $sub == remove ]] && { _ceph_upmapper_list "$cur" < <(_ceph_upmapper_hosts); return; }
    fi
    _ceph_upmapper_add "$cur" < <(_ceph_upmapper_opts "$cmd" "$sub" | cut -f1)
}

complete -F _ceph_upmapper ceph-upmapper
