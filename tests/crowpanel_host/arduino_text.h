// Host stand-in for the part of Arduino's String that the panel's artwork
// code uses. Shared by the host programs that compile that code unchanged.
#pragma once

#include <cctype>
#include <cstddef>
#include <string>

class String : public std::string {
public:
    String() {}
    String(const char *text) : std::string(text ? text : "") {}
    String(const std::string &text) : std::string(text) {}
    bool startsWith(const String &prefix) const {
        return size() >= prefix.size() && compare(0, prefix.size(), prefix) == 0;
    }
    bool endsWith(const String &suffix) const {
        return size() >= suffix.size() && compare(size() - suffix.size(), suffix.size(), suffix) == 0;
    }
    int indexOf(char wanted, size_t from = 0) const {
        const size_t at = find(wanted, from);
        return at == npos ? -1 : static_cast<int>(at);
    }
    int lastIndexOf(char wanted) const {
        const size_t at = rfind(wanted);
        return at == npos ? -1 : static_cast<int>(at);
    }
    String substring(size_t from) const { return from >= size() ? String() : String(substr(from)); }
    String substring(size_t from, size_t to) const {
        if (to > size()) to = size();
        return from >= to ? String() : String(substr(from, to - from));
    }
    void toLowerCase() {
        for (size_t i = 0; i < size(); ++i) (*this)[i] = static_cast<char>(tolower(static_cast<unsigned char>((*this)[i])));
    }
};
