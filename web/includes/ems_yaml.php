<?php
/**
 * Reads the YAML of the site files (devices.<site>.yaml, web.<site>.yaml):
 * mappings, lists, one-line `[…]` and `{…}`, quoted and plain values, comments.
 * No PHP extension needed on a shared host. Anything else (anchors, several
 * lines for one value) is not supported; tests/test_web_config.py checks that
 * this reader and PyYAML, which the collector uses, read the same thing.
 */

/** A plain (unquoted) value. */
function ems_yaml_plain(string $v)
{
    if (preg_match('/^-?\d+$/', $v)) return (int)$v;
    if (preg_match('/^-?\d+\.\d+$/', $v)) return (float)$v;
    $lower = strtolower($v);
    if ($lower === 'true') return true;
    if ($lower === 'false') return false;
    if ($lower === 'null' || $v === '~' || $v === '') return null;
    return $v;
}

/** The value starting at $v[$at], up to a character of $end at this level. */
function ems_yaml_value(string $v, int &$at, string $end)
{
    $at += strspn($v, ' ', $at);
    $c = $v[$at] ?? '';
    if ($c === '"' || $c === "'") {
        $re = $c === '"' ? '/\G"((?:[^"\\\\]|\\\\.)*)"/' : "/\\G'((?:[^']|'')*)'/";
        if (preg_match($re, $v, $m, 0, $at)) {
            $at += strlen($m[0]);
            return $c === "'" ? str_replace("''", "'", $m[1])
                : preg_replace_callback('/\\\\(.)/', static fn($e) => ['n' => "\n", 't' => "\t"][$e[1]] ?? $e[1], $m[1]);
        }
    }
    if ($c === '[' || $c === '{') {
        $close = $c === '[' ? ']' : '}';
        $out = [];
        $at++;
        while ($at < strlen($v)) {
            $at += strspn($v, ' ,', $at);
            if (($v[$at] ?? $close) === $close) break;
            if ($c === '[') {
                $out[] = ems_yaml_value($v, $at, ',]');
            } elseif (preg_match('/\G([A-Za-z0-9_.-]+)\s*:\s*/', $v, $m, 0, $at)) {
                $at += strlen($m[0]);
                $out[$m[1]] = ems_yaml_value($v, $at, ',}');
            } else {
                $at += max(1, strcspn($v, ',}', $at));      // not "key: value": skipped
            }
        }
        $at++;
        return $out;
    }
    $len = $end === '' ? strlen($v) - $at : strcspn($v, $end, $at);
    $plain = substr($v, $at, $len);
    $at += $len;
    return ems_yaml_plain(trim($plain));
}

function ems_yaml_scalar(string $v)
{
    $v = trim($v);
    if ($v === '' || $v[0] === '#') return null;
    if (strpos('"\'[{', $v[0]) === false) $v = preg_replace('/\s+#.*$/', '', $v);
    $at = 0;
    return ems_yaml_value($v, $at, '');
}

/**
 * @return array<string,mixed> nested mapping
 */
function ems_yaml_parse(string $text): array
{
    // Tokenise: one entry per significant line. List items ("- key: value")
    // get their content re-anchored 2 columns right ("- " width) so item
    // content and continuation keys share one effective indent; the `item`
    // flag marks the first line of a list entry.
    $toks = [];
    foreach (preg_split('/\r\n|\r|\n/', $text) as $line) {
        if (trim($line) === '' || preg_match('/^\s*#/', $line)) {
            continue;
        }
        $indent = strlen($line) - strlen(ltrim($line, ' '));
        $body = ltrim($line);
        if (preg_match('/^-\s+(.*)$/', $body, $m)) {
            $toks[] = ['i' => $indent + 2, 'body' => $m[1], 'item' => true];
        } else {
            $toks[] = ['i' => $indent, 'body' => $body, 'item' => false];
        }
    }

    $pos = 0;
    $n = count($toks);

    // Split "key: rest" — returns [key, rest] or null when not a key line.
    $keyLine = function (string $body): ?array {
        return preg_match('/^([A-Za-z0-9_.-]+):(?:\s+(.*))?$/', $body, $m)
            ? [$m[1], trim(preg_replace('/^#.*$/', '', $m[2] ?? ''))]
            : null;
    };

    $parseMap = function (int $indent) use (&$parseMap, &$parseSeq, $keyLine, &$toks, &$pos, $n): array {
        $map = [];
        while ($pos < $n) {
            $t = $toks[$pos];
            if ($t['i'] < $indent || $t['item']) {
                break; // dedent or list boundary → caller decides
            }
            $kl = $keyLine($t['body']);
            if ($kl === null) {
                $pos++;
                continue; // stray line — skip
            }
            [$key, $rest] = $kl;
            $pos++;
            if ($rest !== '') {
                $map[$key] = ems_yaml_scalar($rest);
                continue;
            }
            if ($pos < $n && $toks[$pos]['i'] > $indent) {
                $next = $toks[$pos];
                $map[$key] = $next['item']
                    ? $parseSeq($next['i'])
                    : $parseMap($next['i']);
            } else {
                $map[$key] = null;
            }
        }
        return $map;
    };

    $parseSeq = function (int $indent) use (&$parseMap, &$parseSeq, $keyLine, &$toks, &$pos, $n): array {
        $seq = [];
        while ($pos < $n) {
            $t = $toks[$pos];
            if ($t['i'] < $indent || !$t['item']) {
                break;
            }
            if ($t['i'] > $indent) {
                $pos++;
                continue; // stray deeper line — skip
            }
            $kl = $keyLine($t['body']);
            $pos++;
            if ($kl === null) {
                $seq[] = ems_yaml_scalar($t['body']); // plain scalar item
                continue;
            }
            [$key, $rest] = $kl;
            $item = [];
            if ($rest !== '') {
                $item[$key] = ems_yaml_scalar($rest);
            } elseif ($pos < $n && $toks[$pos]['i'] > $indent) {
                $next = $toks[$pos];
                $item[$key] = $next['item']
                    ? $parseSeq($next['i'])
                    : $parseMap($next['i']);
            } else {
                $item[$key] = null;
            }
            // Continuation keys of the same list entry sit at its effective
            // indent and are plain map lines.
            $item = array_merge($item, $parseMap($indent));
            $seq[] = $item;
        }
        return $seq;
    };

    return $n ? $parseMap($toks[0]['i']) : [];
}
