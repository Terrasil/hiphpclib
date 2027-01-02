// Build against AMD's ADLX SDK. The bridge emits only numeric control state and BDF.
// See AMD's WorkWithADL and ManualGraphicsTuning C++ examples on GPUOpen.
#define NOMINMAX
#include <windows.h>
#include "SDK/ADLXHelper/Windows/Cpp/ADLXHelper.h"
#include "SDK/Include/ADLXDefines.h"
#include "SDK/Include/IGPUManualGFXTuning.h"
#include "SDK/Include/IGPUTuning.h"
#include <charconv>
#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

using namespace adlx;
namespace {
static_assert(sizeof(void*) == 8, "Use an x64 MSVC developer environment.");

void checked(ADLX_RESULT result, const char* action) {
    if (result == ADLX_RESET_NEEDED)
        throw std::runtime_error("ADLX_RESET_NEEDED. Automatic tuning conflicts with this request. No reset performed.");
    if (ADLX_FAILED(result))
        throw std::runtime_error(std::string(action) + " failed, ADLX code " + std::to_string(int(result)));
}

int number(std::string_view text) {
    int value{};
    auto end = text.data() + text.size();
    auto result = std::from_chars(text.data(), end, value);
    if (result.ec != std::errc{} || result.ptr != end)
        throw std::invalid_argument("Invalid integer");
    return value;
}

void* __stdcall allocate(int size) { return size > 0 ? std::malloc(size) : nullptr; }
void __stdcall deallocate(void** ptr) {
    if (ptr) {
        std::free(*ptr);
        *ptr = nullptr;
    }
}

struct Context {
    using Create = int (*)(decltype(&allocate), int, void**, int);
    using Destroy = int (*)(void*);
    HMODULE library{};
    Destroy destroy{};
    void* handle{};
    ADLXHelper adlxHelper;
    bool started = false;

    void start() {
        library = LoadLibraryExW(L"atiadlxx.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (!library) throw std::runtime_error("AMD display driver missing atiadlxx.dll");
        auto create = reinterpret_cast<Create>(GetProcAddress(library, "ADL2_Main_ControlX2_Create"));
        destroy = reinterpret_cast<Destroy>(GetProcAddress(library, "ADL2_Main_Control_Destroy"));
        if (!create || !destroy || create(allocate, 1, &handle, 1) != 0 || !handle)
            throw std::runtime_error("ADL2 initialization failed");
        checked(adlxHelper.InitializeWithCallerAdl(handle, deallocate), "ADLX initialization");
        started = true;
    }

    ~Context() {
        if (started) adlxHelper.Terminate();
        if (destroy && handle) destroy(handle);
        if (library) FreeLibrary(library);
    }
};

struct Field {
    bool freq;
    const char* key = nullptr;
    adlx_int value{};
    ADLX_IntRange range{};

    bool valid(int requested) const {
        return range.step > 0 && range.minValue <= requested && requested <= range.maxValue &&
            (static_cast<long long>(requested) - range.minValue) % range.step == 0;
    }

    void read(IADLXManualGraphicsTuning2Ptr& manual) {
        key = nullptr;
        auto getRange = freq ? manual->GetGPUMaxFrequencyRange(&range) : manual->GetGPUVoltageRange(&range);
        if (ADLX_FAILED(getRange)) return;
        auto get = freq ? manual->GetGPUMaxFrequency(&value) : manual->GetGPUVoltage(&value);
        if (ADLX_FAILED(get) || range.minValue >= range.maxValue || !valid(value)) return;
        // Navi4+ uses signed offsets. Only expose ranges with unambiguous units.
        if (range.minValue < 0 && range.maxValue >= 0)
            key = freq ? "max_frequency_offset_mhz" : "voltage_offset_mv";
        else if (range.minValue > 0)
            key = freq ? "max_frequency_mhz" : "voltage_mv";
    }

    void emit() const {
        if (key) std::cout << key << ' ' << value << ' ' << range.minValue << ' '
                           << range.maxValue << ' ' << range.step << '\n';
    }
};

void execute(int argc, char** argv) {
    const bool write = argc == 8 && std::string_view(argv[4]) == "set";
    if (!write && !(argc == 5 && std::string_view(argv[4]) == "read"))
        throw std::invalid_argument("Expected B D F read or B D F set NAME OLD NEW");
    const int bus = number(argv[1]), dev = number(argv[2]), fn = number(argv[3]);
    if (bus < 0 || bus > 255 || dev < 0 || dev > 31 || fn < 0 || fn > 7)
        throw std::invalid_argument("Invalid BDF");

    Context context;
    context.start();
    auto* mapping = context.adlxHelper.GetAdlMapping();
    auto* system = context.adlxHelper.GetSystemServices();
    if (!mapping || !system) throw std::runtime_error("ADLX mapping or services unavailable");
    IADLXGPUPtr gpu;
    checked(mapping->GetADLXGPUFromBdf(bus, dev, fn, &gpu), "Resolve PCI address");
    if (!gpu) throw std::runtime_error("GPU missing");
    adlx_int b{}, d{}, f{};
    checked(mapping->BdfFromADLXGPU(gpu, &b, &d, &f), "Verify PCI address");
    if (b != bus || d != dev || f != fn) throw std::runtime_error("ADLX PCI mismatch");
    const char* vendor = nullptr;
    checked(gpu->VendorId(&vendor), "Read GPU vendor");
    if (!vendor || (std::string_view(vendor) != "1002" && std::string_view(vendor) != "0x1002"))
        throw std::runtime_error("GPU is not an AMD adapter");

    IADLXGPUTuningServicesPtr services;
    checked(system->GetGPUTuningServices(&services), "Get GPU tuning services");
    if (!services) throw std::runtime_error("GPU tuning service unavailable");
    adlx_bool supported = false;
    checked(services->IsSupportedManualGFXTuning(gpu, &supported), "Check manual graphics tuning");
    if (!supported) throw std::runtime_error("Manual graphics tuning unavailable on this GPU");
    IADLXInterfacePtr generic;
    checked(services->GetManualGFXTuning(gpu, &generic), "Get manual graphics tuning");
    if (!generic) throw std::runtime_error("Missing ADLX tuning interface");
    IADLXManualGraphicsTuning2Ptr manual(generic);
    if (!manual) throw std::runtime_error("ManualGraphicsTuning2 not supported");

    Field clock{true}, voltage{false};
    clock.read(manual);
    voltage.read(manual);
    if (write) {
        std::string_view key(argv[5]);
        auto* field = clock.key && key == clock.key ? &clock :
                      voltage.key && key == voltage.key ? &voltage : nullptr;
        const int previous = number(argv[6]), target = number(argv[7]);
        if (!field || field->value != previous || !field->valid(target))
            throw std::invalid_argument("ADLX setting changed, unavailable, or outside range");
        auto result = field->freq ? manual->SetGPUMaxFrequency(target) : manual->SetGPUVoltage(target);
        checked(result, "Apply ADLX setting");
        clock.read(manual);
        voltage.read(manual);
        if (!field->key || key != field->key || field->value != target)
            throw std::runtime_error("ADLX read-back mismatch");
    }
    // Frame the protocol independently of any ADLX library diagnostics.
    std::cout << "\nHIPHPCLIB-ADLX1 " << bus << ' ' << dev << ' ' << fn << '\n';
    clock.emit();
    voltage.emit();
    std::cout << "HIPHPCLIB-ADLX1-END\n" << std::flush;
}
}  // namespace

int main(int argc, char** argv) {
    try {
        execute(argc, argv);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
