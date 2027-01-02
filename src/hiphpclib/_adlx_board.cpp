// Dedicated read-only ADLX collector. Keep it independent of the tuning binary.
// See GPUOpen IADLXPerformanceMonitoringServices and IADLXGPUMetrics.
#define NOMINMAX
#include <windows.h>
#include "SDK/ADLXHelper/Windows/Cpp/ADLXHelper.h"
#include "SDK/Include/ADLXDefines.h"
#include "SDK/Include/IPerformanceMonitoring.h"
#include <iomanip>
#include <cmath>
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

void monitor(int argc, char** argv) {
    if (argc != 4) throw std::invalid_argument("Expected PCI bus device function");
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

    IADLXPerformanceMonitoringServicesPtr perf;
    checked(system->GetPerformanceMonitoringServices(&perf), "Get performance monitoring services");
    if (!perf) throw std::runtime_error("Performance monitoring unavailable");
    IADLXGPUMetricsSupportPtr support;
    checked(perf->GetSupportedGPUMetrics(gpu, &support), "Query performance metric support");
    if (!support) throw std::runtime_error("Missing metric support interface");
    adlx_bool available = false;
    checked(support->IsSupportedGPUTotalBoardPower(&available), "Check board power support");
    if (!available) throw std::runtime_error("GPUTotalBoardPower unavailable on this GPU");

    adlx_int interval = 0;
    if (ADLX_FAILED(perf->GetSamplingInterval(&interval))) interval = 0;
    std::cout << "\nHIPHPCLIB-TBP1 READY " << b << ' ' << d << ' ' << f << ' '
              << interval << std::endl;
    std::string command;
    while (std::getline(std::cin, command)) {
        if (command != "read") throw std::invalid_argument("Expected read");
        IADLXGPUMetricsPtr sample;
        auto status = perf->GetCurrentGPUMetrics(gpu, &sample);
        adlx_double watts = 0;
        adlx_int64 stamp = -1;
        if (!ADLX_FAILED(status) && sample) {
            status = sample->GPUTotalBoardPower(&watts);
            if (ADLX_FAILED(sample->TimeStamp(&stamp))) stamp = -1;
        }
        if (ADLX_FAILED(status) || !sample || !std::isfinite(watts) || watts <= 0) {
            std::cout << "\nHIPHPCLIB-TBP1 MISSING " << int(status) << std::endl;
        } else {
            // Watts and driver timestamp in ms. Do not mix with PMLOG raw sensors.
            std::cout << "\nHIPHPCLIB-TBP1 SAMPLE " << std::setprecision(17) << watts
                      << ' ' << stamp << std::endl;
        }
    }
}
}  // namespace

int main(int argc, char** argv) {
    try {
        monitor(argc, argv);
        return 0;
    } catch (const std::exception& e) {
        std::cout << "\nHIPHPCLIB-TBP1 ERROR " << e.what() << std::endl;
        return 1;
    }
}
