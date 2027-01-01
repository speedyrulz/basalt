// src/program/grammar/schema_convert_required.cpp - objects completed by an anyOf of required lists, and the key order.
#include "schema_convert_internal.hpp"
#include "basalt/log.hpp"

#include <algorithm>
#include <iterator>
#include <map>
#include <optional>

namespace basalt::program::grammar {

namespace schema_convert_detail {

namespace {

using Lists = std::set<std::vector<size_t>>;   // alternatives: each the properties still to write, sorted
using State = std::vector<Lists>;              // one entry for every anyOf still to meet

// Drops every alternative that asks for all another one asks for. False when one asks for nothing: the anyOf is met.
bool keep_smallest(Lists& lists) {
    if (!lists.empty() && lists.begin()->empty()) return false;
    std::unordered_set<size_t> single;
    for (const auto& list : lists)
        if (list.size() == 1) single.insert(list[0]);
    for (auto it = lists.begin(); it != lists.end();) {
        const bool holds_single = it->size() > 1 && std::any_of(it->begin(), it->end(), [&](size_t p) { return single.count(p) != 0; });
        it = holds_single ? lists.erase(it) : std::next(it);
    }
    if (lists.size() - single.size() > kMaxRequiredStates) return true;   // too many to be written out anyway
    for (auto it = lists.begin(); it != lists.end();) {
        const bool holds_other = it->size() > 2 && std::any_of(lists.begin(), lists.end(), [&](const std::vector<size_t>& other) {
            return other.size() > 1 && other.size() < it->size() && std::includes(it->begin(), it->end(), other.begin(), other.end());
        });
        it = holds_other ? lists.erase(it) : std::next(it);
    }
    return true;
}

// Numbers a state after every state it leads to; false past `limit` of them, or once more than `work` names were copied.
bool number_states(const State& state, size_t limit, size_t n_properties, size_t& work, std::map<State, size_t>& ids, RequiredStates& out) {
    if (ids.size() >= limit) return false;
    ids.emplace(state, 0);
    constexpr size_t stays = (std::numeric_limits<size_t>::max)();
    std::vector<size_t> next(n_properties, stays);
    std::set<size_t> keys;
    for (const auto& lists : state) {
        for (const auto& list : lists) keys.insert(list.begin(), list.end());
    }
    for (const size_t key : keys) {
        State after;
        for (const auto& lists : state) {
            if (lists.count({key}) != 0) continue;   // met by this key alone
            Lists rest;
            for (const auto& list : lists) {
                if (work < list.size()) return false;
                work -= list.size();
                std::vector<size_t> left;
                for (const size_t p : list)
                    if (p != key) left.push_back(p);
                rest.insert(std::move(left));
            }
            if (keep_smallest(rest)) after.push_back(std::move(rest));
        }
        if (after.empty()) {
            next[key] = 0;
            continue;
        }
        if (ids.find(after) == ids.end() && !number_states(after, limit, n_properties, work, ids, out)) return false;
        next[key] = ids.at(after);
    }
    const size_t id = out.next.size();
    for (auto& to : next)
        if (to == stays) to = id;
    ids[state] = id;
    out.next.push_back(std::move(next));
    return true;
}

}  // namespace

RequiredStates required_states(const std::vector<std::string>& properties, const std::unordered_set<std::string>& required,
                               const std::vector<const SchemaNode*>& objects, bool closed, size_t limit) {
    const RequiredStates nothing{{std::vector<size_t>(properties.size(), 0)}};
    std::unordered_map<std::string, size_t> index;
    State start;
    for (const SchemaNode* object : objects) {
        if (object->required_any.empty()) continue;
        if (index.empty()) {
            for (size_t i = 0; i < properties.size(); ++i) index.emplace(properties[i], i);
        }
        Lists lists;
        for (const auto& names : object->required_any) {
            std::set<size_t> list;
            bool possible = true;
            for (const auto& name : names) {
                const auto it = index.find(name);
                if (it == index.end()) possible = possible && !closed;   // an open object may take it, unchecked
                else if (required.count(name) == 0) list.insert(it->second);
            }
            if (possible) lists.emplace(list.begin(), list.end());
        }
        // with no alternative this object can meet, the properties still hold
        if (!lists.empty() && keep_smallest(lists)) start.push_back(std::move(lists));
    }
    if (start.empty()) return nothing;
    RequiredStates states = nothing;
    std::map<State, size_t> ids{{State{}, 0}};
    // the alternatives are left to the client past the limit, the properties still hold
    size_t work = 1000000;
    if (number_states(start, limit, properties.size(), work, ids, states)) return states;
    basalt::log::warn("basalt grammar", "a JSON schema has too many combinations of required properties, leaving the choice out");
    return nothing;
}

}  // namespace schema_convert_detail

std::string SchemaConverter::Impl::object_in_order(const std::vector<ObjectKey>& keys, const std::string& extra,
                                                   const RequiredStates& states, const std::string& pre) {
    // rest(i): in one state, the keys from i on after a written key; first(i): the first written key is i or a later one.
    // Without a value, no key from i on leads to a complete object.
    using Row = std::vector<std::optional<std::string>>;
    const size_t n = keys.size();
    size_t first_required = n;
    for (size_t i = 0; i < n && first_required == n; i++)
        if (keys[i].required) first_required = i;
    const size_t start = states.start();
    std::vector<Row> rest(states.next.size(), Row(n + 1));
    Row first(n + 1);
    rest[0][n] = extra.empty() ? "" : add_rule(pre + "rest" + std::to_string(n), "( \",\" space " + extra + " )*");
    if (start == 0) first[n] = extra.empty() ? "" : extra + " " + *rest[0][n];
    for (size_t s = 0; s < states.next.size(); s++) {
        const std::string state = s == 0 ? "" : "-" + std::to_string(s);
        for (size_t i = n; i-- > 0;) {
            const std::string& kv = keys[i].rule;
            const size_t to = states.next[s][keys[i].property];
            std::optional<std::string> open;
            if (const auto& tail = rest[to][i + 1]) open = tail->empty() ? kv : kv + " " + *tail;
            const auto& skip = rest[s][i + 1];
            const std::string rest_name = pre + "rest" + std::to_string(i) + state;
            if (keys[i].required) {
                if (open) rest[s][i] = add_rule(rest_name, "\",\" space " + *open);
            } else if (to == s) {
                if (skip) rest[s][i] = add_rule(rest_name, "( \",\" space " + kv + " )?" + (skip->empty() ? "" : " " + *skip));
            } else if (open) {
                rest[s][i] = add_rule(rest_name, "\",\" space " + *open + (skip ? " | " + *skip : ""));
            } else {
                rest[s][i] = skip;
            }
            if (s != start || i > first_required) continue;
            const auto& later = first[i + 1];
            if (!open) {
                if (!keys[i].required) first[i] = later;
            } else if (keys[i].required || !later || later->empty()) {
                first[i] = open;
            } else {
                first[i] = add_rule(pre + "first" + std::to_string(i) + state, *open + " | " + *later);
            }
        }
    }
    const std::string body = *first[0];
    const bool may_be_empty = first_required == n && start == 0;
    return "\"{\" space " + (may_be_empty ? "( " + body + " )?" : body) + " space \"}\"";
}

std::string SchemaConverter::Impl::object_any_order(const std::vector<ObjectKey>& keys, const std::string& extra,
                                                    const RequiredStates& states, const std::string& pre) {
    std::vector<std::string> required, optional;
    for (const auto& key : keys) (key.required ? required : optional).push_back(key.rule);
    if (!extra.empty()) optional.push_back(extra);
    const std::string suffix = " " + add_rule(pre + "opt-suf", "( \",\" space " + add_rule(pre + "opt", join(optional, " | ")) + " )*");
    // rules[left][s]: what follows while `left` of the required keys are missing in state s. `left` is a set when they come
    // in any order, a count of the last ones when they keep their order.
    const size_t n = required.size();
    const bool permute = n <= max_permute;
    const size_t all = permute ? ((size_t) 1 << n) - 1 : n;
    std::vector<std::vector<std::string>> rules(all + 1, std::vector<std::string>(states.next.size()));
    for (size_t s = 0; s < states.next.size(); s++) {
        // the optional keys that change nothing may repeat before the next one that does, which is written once
        std::vector<std::string> same;
        std::map<size_t, std::vector<std::string>> moves;
        for (const auto& key : keys) {
            const size_t to = states.next[s][key.property];
            if (!key.required) (to == s ? same : moves[to]).push_back(key.rule);
        }
        if (!extra.empty()) same.push_back(extra);
        const std::string before =
            same.empty() ? "" : add_rule(pre + "opt-pre", "( " + add_rule(pre + "opt", join(same, " | ")) + " \",\" space )*") + " ";
        std::map<size_t, std::string> picks;
        for (const auto& move : moves) picks[move.first] = add_rule(pre + "pick", join(move.second, " | "));
        for (size_t left = 0; left <= all; left++) {
            if (left == 0 && s == 0) continue;
            std::vector<std::string> alts;
            const auto add = [&](const std::string& kv, size_t left_after, size_t to) {
                alts.push_back(before + kv + (left_after == 0 && to == 0 ? suffix : " \",\" space " + rules[left_after][to]));
            };
            for (size_t i = 0; permute && i < n; i++)
                if (left >> i & 1) add(required[i], left & ~((size_t) 1 << i), s);
            if (!permute && left > 0) add(required[n - left], left - 1, s);
            for (const auto& pick : picks) add(pick.second, left, pick.first);
            rules[left][s] = add_rule(pre + "req" + std::to_string(left) + "-" + std::to_string(s), join(alts, " | "));
        }
    }
    return "\"{\" space " + rules[all][states.start()] + " space \"}\"";
}

}  // namespace basalt::program::grammar
