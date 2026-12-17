// One implementation compiled separately for each vendor. Native CUDA is
// available for hosts without HIP headers for the NVIDIA backend.
#ifdef HIPHPCLIB_CUDA
#include <cuda_runtime.h>
#else
#include <hip/hip_runtime.h>
#endif

#include "protocol.hpp"

namespace hiphpclib {

namespace runtime {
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
        throw std::runtime_error(std::string(operation) + ": " + error_string(status));
    }
}

template <class Value>
class DeviceBuffer {
public:
    DeviceBuffer() = default;
    DeviceBuffer(const DeviceBuffer&) = delete;
    DeviceBuffer& operator=(const DeviceBuffer&) = delete;

    ~DeviceBuffer() {
        if (data_) {
            release(data_);
        }
    }

    void reserve(std::size_t count) {
        if (count <= capacity_) {
            return;
        }
        if (data_) {
            check(release(data_), "release");
            data_ = nullptr;
        }
        void* ptr = nullptr;
        check(allocate(&ptr, count * sizeof(Value)), "allocate");
        data_ = static_cast<Value*>(ptr);
        capacity_ = count;
    }

    void upload(const std::vector<Value>& source) {
        if (source.empty()) {
            return;
        }
        reserve(source.size());
        check(copy(data_, source.data(), source.size() * sizeof(Value), to_device), "upload");
    }

    Value* data() const {
        return data_;
    }

private:
    Value* data_ = nullptr;
    std::size_t capacity_ = 0;
};

}  // namespace runtime

__global__ void render_kernel(Settings settings, const int* rows, int count, Pixel* output) {
    const int index = blockIdx.x * blockDim.x + threadIdx.x;
    if (index < count) {
        const int row = index / settings.width;
        const int x = index - row * settings.width;
        output[index] = render_pixel(settings, x, rows[row]);
    }
}

class GpuBackend {
public:
    explicit GpuBackend(int index) : index_(index) {
        runtime::check(runtime::set_device(index), "set device");
        runtime::check(runtime::properties(&properties_, index), "get properties");
    }

    std::string description() const {
        char pci[64]{};
        runtime::check(runtime::pci_id(pci, sizeof(pci), index_), "get PCI address");
        return std::string(runtime::platform) + " " + properties_.name + " PCI " + pci;
    }

    static void list() {
        int count = 0;
        runtime::check(runtime::device_count(&count), "get count");
        for (int index = 0; index < count; ++index) {
            const GpuBackend device(index);
            std::cout << index << ' ' << device.description() << '\n';
        }
    }

    void prepare(const Job& job) {
        require(job.tuning > 0 && job.tuning <= properties_.maxThreadsPerBlock,
                "Invalid GPU block size");
        rows_.upload(job.rows);
        pixels_.reserve(job.pixels.size());
        settings_ = job.settings;
        if (job.geometry) {
            nodes_.upload(job.geometry->nodes);
            objects_.upload(job.geometry->objects);
            settings_.custom.nodes = nodes_.data();
            settings_.custom.objects = objects_.data();
        }
        runtime::check(runtime::synchronize(), "prepare");
    }

    void render(Job& job) {
        const int count = static_cast<int>(job.pixels.size());
        const int block = job.tuning;
        const int grid = (count + block - 1) / block;
        render_kernel<<<grid, block>>>(settings_, rows_.data(), count, pixels_.data());
        runtime::check(runtime::last_error(), "kernel launch");
        runtime::check(runtime::copy(job.pixels.data(), pixels_.data(),
                                     job.pixels.size() * sizeof(Pixel), runtime::to_host),
                       "read back image");
        runtime::check(runtime::synchronize(), "finish render");
    }

private:
    int index_;
    runtime::Properties properties_{};
    Settings settings_{};
    runtime::DeviceBuffer<render_detail::Node> nodes_;
    runtime::DeviceBuffer<render_detail::Primitive> objects_;
    runtime::DeviceBuffer<int> rows_;
    runtime::DeviceBuffer<Pixel> pixels_;
};

}  // namespace hiphpclib

int main(int argc, char** argv) {
    return hiphpclib::serve<hiphpclib::GpuBackend>(argc, argv);
}
