#pragma once

#ifdef HIPHPCLIB_CUDA
#include <cuda_runtime.h>
#else
#include <hip/hip_runtime.h>
#endif

#include <cstddef>
#include <limits>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>

namespace hiphpclib::runtime {

#ifdef HIPHPCLIB_CUDA
using Properties = cudaDeviceProp;
constexpr auto success = cudaSuccess;
constexpr auto error_string = cudaGetErrorString;
constexpr auto set_device = cudaSetDevice;
constexpr auto device_count = cudaGetDeviceCount;
constexpr auto properties = cudaGetDeviceProperties;
constexpr auto pci_id = cudaDeviceGetPCIBusId;
constexpr cudaError_t (*allocate)(void**, std::size_t) = cudaMalloc;
constexpr auto release = cudaFree;
constexpr auto copy = cudaMemcpy;
constexpr auto to_device = cudaMemcpyHostToDevice;
constexpr auto to_host = cudaMemcpyDeviceToHost;
constexpr auto last_error = cudaGetLastError;
constexpr auto synchronize = cudaDeviceSynchronize;
constexpr auto platform = "CUDA";
#else
using Properties = hipDeviceProp_t;
constexpr auto success = hipSuccess;
constexpr auto error_string = hipGetErrorString;
constexpr auto set_device = hipSetDevice;
constexpr auto device_count = hipGetDeviceCount;
constexpr auto properties = hipGetDeviceProperties;
constexpr auto pci_id = hipDeviceGetPCIBusId;
constexpr hipError_t (*allocate)(void**, std::size_t) = hipMalloc;
constexpr auto release = hipFree;
constexpr auto copy = hipMemcpy;
constexpr auto to_device = hipMemcpyHostToDevice;
constexpr auto to_host = hipMemcpyDeviceToHost;
constexpr auto last_error = hipGetLastError;
constexpr auto synchronize = hipDeviceSynchronize;
#ifdef __HIP_PLATFORM_NVIDIA__
constexpr auto platform = "HIP NVIDIA";
#else
constexpr auto platform = "HIP AMD";
#endif
#endif

template <class Status>
void check(Status status, const char* operation) {
    if (status != success) {
        const char* message = error_string(status);
        throw std::runtime_error(std::string(operation) + " code=" +
                                 std::to_string(static_cast<int>(status)) + " " +
                                 (message ? message : "unknown device error"));
    }
}

struct DeviceInfo {
    int index;
    std::string name;
    std::string pci_address;
    int max_threads_per_block;
};

inline std::vector<DeviceInfo> list_devices() {
    int count = 0;
    check(device_count(&count), "get device count");
    std::vector<DeviceInfo> devices;
    devices.reserve(count);
    for (int index = 0; index < count; ++index) {
        Properties info{};
        char pci[64]{};
        check(properties(&info, index), "get device properties");
        check(pci_id(pci, sizeof(pci), index), "get PCI address");
        devices.push_back({index, info.name, pci, info.maxThreadsPerBlock});
    }
    return devices;
}

template <class Value>
class DeviceBuffer {
    static_assert(std::is_trivially_copyable_v<Value>, "GPU transfers copy raw bytes");

public:
    DeviceBuffer() = default;
    DeviceBuffer(const DeviceBuffer&) = delete;
    DeviceBuffer& operator=(const DeviceBuffer&) = delete;

    ~DeviceBuffer() {
        if (data_) {
            release(data_);
        }
    }

    // Growing scratch storage discards old contents. Release before allocating
    // so the peak memory footprint does not include two large allocations.
    void reserve(std::size_t count) {
        if (count <= capacity_) {
            return;
        }
        if (count > (std::numeric_limits<std::size_t>::max)() / sizeof(Value)) {
            throw std::length_error("Device allocation size overflow");
        }
        if (data_) {
            check(release(data_), "release");
            data_ = nullptr;
            capacity_ = 0;
        }
        void* ptr = nullptr;
        check(allocate(&ptr, count * sizeof(Value)), "allocate");
        data_ = static_cast<Value*>(ptr);
        capacity_ = count;
    }

    void upload(const std::vector<Value>& source) {
        if (!source.empty()) {
            reserve(source.size());
            check(copy(data_, source.data(), source.size() * sizeof(Value), to_device), "upload");
        }
    }

    void download(std::vector<Value>& destination) const {
        if (destination.size() > capacity_) {
            throw std::length_error("Download exceeds device capacity");
        }
        if (!destination.empty()) {
            const auto bytes = destination.size() * sizeof(Value);
            check(copy(destination.data(), data_, bytes, to_host), "download");
        }
    }

    Value* data() const {
        return data_;
    }

    std::size_t capacity() const {
        return capacity_;
    }

private:
    Value* data_ = nullptr;
    std::size_t capacity_ = 0;
};

}  // namespace hiphpclib::runtime
