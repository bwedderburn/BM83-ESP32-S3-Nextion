// An SD card held in memory, for host programs that compile the panel's cover
// cache unchanged. It stands in for the SD and File calls that code makes.
//
// The folder is modelled as a FAT directory: entries are listed in the order
// they were created, a removed file frees its place and the next file created
// takes the first free place, and a rename does not overwrite. Three switches
// make the card misbehave the way a full or worn card does.
#pragma once

#include "arduino_text.h"

#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#define FILE_READ "r"
#define FILE_WRITE "w"

namespace memory_card {
struct Slot {
    bool used;
    std::string folder, leaf;
    std::vector<uint8_t> data;
};
static std::vector<Slot> slots;
static std::vector<std::string> folders;
static unsigned long removed = 0, created = 0;
static bool refuse_new_files = false;   // open(..., FILE_WRITE) fails.
static bool cut_writes_short = false;   // write() takes one byte fewer than asked.
static bool refuse_renames = false;

inline void split(const std::string &path, std::string &folder, std::string &leaf) {
    const size_t slash = path.find_last_of('/');
    folder = slash == std::string::npos ? std::string() : path.substr(0, slash);
    leaf = slash == std::string::npos ? path : path.substr(slash + 1);
}
inline int find(const std::string &path) {
    std::string folder, leaf;
    split(path, folder, leaf);
    for (size_t i = 0; i < slots.size(); ++i)
        if (slots[i].used && slots[i].folder == folder && slots[i].leaf == leaf) return static_cast<int>(i);
    return -1;
}
inline int create(const std::string &path) {
    Slot slot = {true, std::string(), std::string(), std::vector<uint8_t>()};
    split(path, slot.folder, slot.leaf);
    ++created;
    for (size_t i = 0; i < slots.size(); ++i)
        if (!slots[i].used) {
            slots[i] = slot;
            return static_cast<int>(i);
        }
    slots.push_back(slot);
    return static_cast<int>(slots.size()) - 1;
}
inline bool is_folder(const std::string &path) {
    for (size_t i = 0; i < folders.size(); ++i)
        if (folders[i] == path) return true;
    return false;
}
// Puts a file on the card as another device or an earlier build left it.
inline void put(const std::string &path, const std::vector<uint8_t> &data) {
    int slot = find(path);
    if (slot < 0) slot = create(path);
    slots[slot].data = data;
}
inline bool has(const std::string &path) { return find(path) >= 0; }
inline std::vector<uint8_t> get(const std::string &path) {
    const int slot = find(path);
    return slot < 0 ? std::vector<uint8_t>() : slots[slot].data;
}
inline size_t count(const char *suffix = "") {
    const size_t size = strlen(suffix);
    size_t found = 0;
    for (size_t i = 0; i < slots.size(); ++i)
        if (slots[i].used && slots[i].leaf.size() >= size &&
            slots[i].leaf.compare(slots[i].leaf.size() - size, size, suffix) == 0) ++found;
    return found;
}
// A blank card: no file, no folder, every switch off.
inline void blank() {
    slots.clear();
    folders.clear();
    removed = created = 0;
    refuse_new_files = cut_writes_short = refuse_renames = false;
}
}  // namespace memory_card

class File {
public:
    File() {}
    explicit operator bool() const { return valid_; }
    bool isDirectory() const { return valid_ && folder_; }
    size_t size() const {
        if (!valid_ || folder_) return 0;
        return writing_ ? memory_card::slots[slot_].data.size() : data_.size();
    }
    size_t read(uint8_t *out, size_t length) {
        if (!valid_ || folder_ || writing_) return 0;
        const size_t left = data_.size() - offset_;
        if (length > left) length = left;
        if (length) memcpy(out, data_.data() + offset_, length);
        offset_ += length;
        return length;
    }
    size_t write(const uint8_t *in, size_t length) {
        if (!valid_ || !writing_) return 0;
        if (memory_card::cut_writes_short && length) --length;
        std::vector<uint8_t> &data = memory_card::slots[slot_].data;
        data.insert(data.end(), in, in + length);
        return length;
    }
    void flush() {}
    void close() { valid_ = false; }
    // The whole path of the folder's next entry, or "" after the last one.
    String getNextFileName(bool *is_folder = nullptr) {
        while (valid_ && folder_ && position_ < memory_card::slots.size()) {
            const memory_card::Slot &slot = memory_card::slots[position_++];
            if (!slot.used || slot.folder != path_) continue;
            if (is_folder) *is_folder = false;
            return String(path_ + "/" + slot.leaf);
        }
        // A folder inside this one is listed after its files.
        while (valid_ && folder_ && position_ - memory_card::slots.size() < memory_card::folders.size()) {
            const std::string &folder = memory_card::folders[position_++ - memory_card::slots.size()];
            std::string parent, leaf;
            memory_card::split(folder, parent, leaf);
            if (parent != path_) continue;
            if (is_folder) *is_folder = true;
            return String(folder);
        }
        return String();
    }

private:
    friend struct MemoryCard;
    bool valid_ = false, folder_ = false, writing_ = false;
    int slot_ = -1;
    size_t offset_ = 0, position_ = 0;
    std::string path_;
    std::vector<uint8_t> data_;
};

struct MemoryCard {
    File open(const String &path, const char *mode = FILE_READ) {
        File file;
        file.path_ = path;
        if (memory_card::is_folder(path)) {
            file.valid_ = file.folder_ = true;
            return file;
        }
        int slot = memory_card::find(path);
        if (mode[0] == 'w') {
            if (memory_card::refuse_new_files) return file;
            if (slot < 0) slot = memory_card::create(path);
            else memory_card::slots[slot].data.clear();
            file.valid_ = file.writing_ = true;
            file.slot_ = slot;
        } else if (slot >= 0) {
            file.valid_ = true;
            file.data_ = memory_card::slots[slot].data;
        }
        return file;
    }
    bool exists(const String &path) { return memory_card::is_folder(path) || memory_card::has(path); }
    bool remove(const String &path) {
        const int slot = memory_card::find(path);
        if (slot < 0) return false;
        memory_card::slots[slot].used = false;
        memory_card::slots[slot].data.clear();
        ++memory_card::removed;
        return true;
    }
    bool rename(const String &from, const String &to) {
        const int source = memory_card::find(from);
        if (memory_card::refuse_renames || source < 0 || memory_card::has(to)) return false;
        // As FAT does it: the new entry is written, then the old one is freed.
        const std::vector<uint8_t> data = memory_card::slots[source].data;
        memory_card::slots[memory_card::create(to)].data = data;
        memory_card::slots[source].used = false;
        memory_card::slots[source].data.clear();
        return true;
    }
    bool mkdir(const String &path) {
        if (!memory_card::is_folder(path)) memory_card::folders.push_back(path);
        return true;
    }
} SD;
