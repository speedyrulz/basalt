// src/models/ernie55/tokenizer/pretok_ernie55.cpp - ERNIE 5.5 pre-tokenizer matching tokenizer.json:
//   1. Isolate number runs (\p{N}+), and in each its decimal digit runs (\p{Nd}+), chunked right-aligned into groups
//      of 3 (e.g. "12345" -> "12", "345"; "123456" -> "123", "456"; "1000\u00b2" -> "1", "000", "\u00b2").
//   2. Isolate CJK/kana runs: [\u4e00-\u9fa5\u3040-\u309f\u30a0-\u30ff]+
//   3. Split remaining text with:
//      [!"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~][A-Za-z]+|[^\r\n\p{L}\p{P}\p{S}]?[\p{L}\p{M}]+| ?[\p{P}\p{S}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+
#include "models/ernie55/adapter.hpp"

#include "unicode_flags.hpp"

namespace basalt::models::ernie55 {

void pretok_ernie55(const char* text, size_t size, std::vector<size_t>& ends) {
    program::tokenizer::pretok_cjk_words(text, size, ends, program::tokenizer::CjkWordMode::Right3Direct);
}

}  // namespace basalt::models::ernie55
