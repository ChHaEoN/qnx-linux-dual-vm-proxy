// replay.cpp -- a fuzz target without libFuzzer: every file named on the command line, or in a directory named there, once.
#include <filesystem>
#include <fstream>
#include <iterator>
#include <vector>

#include "fz.hpp"

int main(int argc, char** argv) {
    namespace fs = std::filesystem;
    std::vector<fs::path> files;
    for (int i = 1; i < argc; ++i) {
        if (!fs::is_directory(argv[i])) files.push_back(argv[i]);
        else
            for (const auto& e : fs::directory_iterator(argv[i])) files.push_back(e.path());
    }
    for (const auto& f : files) {
        std::fprintf(stderr, "%s\n", f.c_str());
        std::ifstream in(f, std::ios::binary);
        const std::vector<char> b((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        LLVMFuzzerTestOneInput(reinterpret_cast<const std::uint8_t*>(b.data()), b.size());
    }
    std::printf("replayed %zu\n", files.size());
    return files.empty() ? 1 : 0;
}
