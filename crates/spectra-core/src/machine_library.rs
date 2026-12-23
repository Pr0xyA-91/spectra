//! Machine Library Matching & Offset Resolution Primitives for SPECTRA.

/// Normalizes an EF hardware code into uppercase trimmed form.
#[inline]
pub fn normalize_ef_code(code: &str) -> String {
    code.trim().to_uppercase()
}

/// Extracts the base EF token (e.g. "EF532M" from "EF532M V01.31") in uppercase.
fn base_ef_token(code: &str) -> String {
    let up = normalize_ef_code(code);
    if let Some(pos) = up.find("EF") {
        let tail = &up[pos..];
        let tok: String = tail
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
            .collect();
        if tok.len() >= 3 {
            return tok;
        }
    }
    up
}

/// Checks whether `needle` appears inside `haystack` on ASCII alphanumeric boundaries.
fn contains_whole_token(haystack: &str, needle: &str) -> bool {
    if needle.is_empty() || haystack.is_empty() {
        return false;
    }
    if haystack == needle {
        return true;
    }
    let h_bytes = haystack.as_bytes();
    let n_len = needle.len();
    let mut start = 0;
    while let Some(idx) = haystack[start..].find(needle) {
        let abs = start + idx;
        let left_ok = abs == 0 || !h_bytes[abs - 1].is_ascii_alphanumeric();
        let right_idx = abs + n_len;
        let right_ok = right_idx >= h_bytes.len() || !h_bytes[right_idx].is_ascii_alphanumeric();
        if left_ok && right_ok {
            return true;
        }
        start = abs + haystack[abs..].chars().next().map_or(1, char::len_utf8);
        if start >= haystack.len() {
            break;
        }
    }
    false
}

/// Checks whether a catalog machine entry matches the active connected hardware identity
/// via article number (authoritative when present), EF firmware family code, or token-bounded model name.
pub fn matches_connected_machine(
    ef_code: &str,
    article_numbers: &[String],
    model_family: &str,
    detected_ef: &str,
    detected_art: &str,
    detected_model: &str,
) -> bool {
    let det_art_raw = detected_art.trim();
    let det_art = if det_art_raw.eq_ignore_ascii_case("unknown")
        || det_art_raw.eq_ignore_ascii_case("n/a")
        || det_art_raw.eq_ignore_ascii_case("none")
    {
        ""
    } else {
        det_art_raw
    };

    let has_entry_arts = article_numbers.iter().any(|a| !a.trim().is_empty());
    if !det_art.is_empty() && has_entry_arts {
        return article_numbers.iter().any(|a| a.trim() == det_art);
    }

    let det_ef = normalize_ef_code(detected_ef);
    let entry_ef = normalize_ef_code(ef_code);
    if !det_ef.is_empty()
        && !entry_ef.is_empty()
        && (entry_ef == det_ef || base_ef_token(&entry_ef) == base_ef_token(&det_ef))
    {
        return true;
    }

    let det_model = detected_model.trim().to_lowercase();
    let mf = model_family.trim().to_lowercase();
    !det_model.is_empty()
        && !mf.is_empty()
        && (contains_whole_token(&det_model, &mf) || contains_whole_token(&mf, &det_model))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_machine_matching_logic() {
        let arts = vec!["15141".to_string(), "15420".to_string()];
        assert!(matches_connected_machine(
            "EF535M",
            &arts,
            "Jura WE8",
            " ef535m ",
            "",
            ""
        ));
        assert!(matches_connected_machine(
            "EF535M",
            &arts,
            "Jura WE8",
            "",
            "15420",
            ""
        ));
        assert!(matches_connected_machine(
            "EF535M",
            &arts,
            "WE8",
            "",
            "",
            "Jura WE8 Chrome"
        ));
        assert!(!matches_connected_machine(
            "EF535M",
            &arts,
            "WE8",
            "EF518M",
            "15084",
            "Impressa XJ5"
        ));
        // Shared EF code disambiguated by article number (E6 15058 vs E60 15082)
        assert!(!matches_connected_machine(
            "EF532M",
            &["15082".to_string()],
            "E60",
            "EF532M V01.31",
            "15058",
            "E6"
        ));
        assert!(matches_connected_machine(
            "EF532M",
            &["15058".to_string()],
            "E6",
            "EF532M V01.31",
            "15058",
            "E6"
        ));
        // Token-bounded model matching: E6 must not match E60 or WE6
        assert!(!matches_connected_machine("EF532M", &[], "E60", "", "", "E6"));
        assert!(!matches_connected_machine("EF532M", &[], "WE6 (EA)", "", "", "E6"));
        // Non-ASCII multi-byte UTF-8 safety in contains_whole_token (must never panic on char boundary)
        assert!(!contains_whole_token("aé", "é"));
        assert!(contains_whole_token("a é", "é"));
    }
}
