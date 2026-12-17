#pragma once

#include "sampling.hpp"
#include "scenes.hpp"

namespace hiphpclib {

struct Pixel {
    float r;
    float g;
    float b;
};

struct Settings {
    int width;
    int height;
    int samples;
    int depth;
    int scene;
    int algorithm;
    unsigned seed;
    render_detail::SceneView custom{};
};

namespace render_detail {

HIPHPCLIB_RENDER_INLINE Ray scatter(const Ray& ray, const Hit& hit, Sampler& rng) {
    const Vec3 point = ray.at(hit.distance) + hit.normal * surface_offset;
    return {point, sample_hemisphere(hit.normal, rng)};
}

HIPHPCLIB_RENDER_INLINE Vec3 ambient_visibility(
    Ray ray,
    int scene,
    Sampler& rng,
    const SceneView* custom = nullptr
) {
    constexpr float radius = 2.5f;
    const Hit surface = trace(ray, scene, far_plane, custom);
    if (surface.distance == far_plane) {
        return {1.0f, 1.0f, 1.0f};
    }

    const Ray probe = scatter(ray, surface, rng);
    const bool clear = trace(probe, scene, radius, custom).distance == radius;
    const float visibility = clear ? 1.0f : 0.0f;
    return {visibility, visibility, visibility};
}

HIPHPCLIB_RENDER_INLINE Vec3 sky(Vec3 direction, const SceneView* custom) {
    constexpr Vec3 horizon{1.00f, 0.95f, 0.85f};
    constexpr Vec3 zenith{0.49f, 0.70f, 0.98f};
    const float elevation = fmaxf(0.0f, fminf(1.0f, direction.y));
    if (custom) {
        return custom->horizon * (1.0f - elevation) + custom->zenith * elevation;
    }
    return horizon * (1.0f - elevation) + zenith * elevation;
}

HIPHPCLIB_RENDER_INLINE Vec3 path_radiance(
    Ray ray,
    int scene,
    int depth,
    Sampler& rng,
    const SceneView* custom
) {
    Vec3 radiance{};
    Vec3 throughput{1.0f, 1.0f, 1.0f};

    for (int bounce = 0; ; ++bounce) {
        const Hit hit = trace(ray, scene, far_plane, custom);
        if (hit.distance == far_plane) {
            return radiance + throughput * sky(ray.direction, custom);
        }
        radiance = radiance + throughput * hit.emission;
        if (bounce == depth) {
            return radiance;
        }

        // Lambertian BRDF * cos(theta) / PDF simplifies to the diffuse albedo.
        throughput = throughput * hit.albedo;
        ray = scatter(ray, hit, rng);
    }
}

}  // namespace render_detail

// The caller validates Settings and supplies global image coordinates, even for
// partial images. There is no mutable state shared by pixels, tiles or devices.
HIPHPCLIB_RENDER_INLINE Pixel render_pixel(const Settings& settings, int x, int y) {
    using namespace render_detail;
    const SceneView* custom = settings.scene == custom_scene ? &settings.custom : nullptr;
    const Camera camera = custom
        ? pixel_camera(custom->camera, x, y)
        : make_camera(settings.width, settings.height, x, y);
    const auto key = pixel_key(settings.seed, x, y);
    Vec3 sum{};

    for (int sample = 0; sample < settings.samples; ++sample) {
        Sampler rng = sample_path(key, sample);
        const Ray ray = camera.primary_ray(rng);
        const Vec3 value = settings.algorithm == 0
            ? ambient_visibility(ray, settings.scene, rng, custom)
            : path_radiance(ray, settings.scene, settings.depth, rng, custom);
        sum = sum + value;
    }

    const Vec3 mean = sum * (1.0f / static_cast<float>(settings.samples));
    return {mean.x, mean.y, mean.z};
}

}  // namespace hiphpclib

#undef HIPHPCLIB_RENDER_INLINE
