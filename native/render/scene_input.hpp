#pragma once

#include "bvh.hpp"

#include <cmath>
#include <istream>
#include <stdexcept>

namespace hiphpclib::render_detail {

inline Vec3 read_vector(std::istream& input) {
    Vec3 value{};
    input >> value.x >> value.y >> value.z;
    if (!input || !std::isfinite(value.x) || !std::isfinite(value.y) || !std::isfinite(value.z)) {
        throw std::runtime_error("Expected a finite scene vector");
    }
    return value;
}

inline Vec3 read_color(std::istream& input, bool reflectance = false) {
    const Vec3 color = read_vector(input);
    if (color.x < 0 || color.y < 0 || color.z < 0) {
        throw std::runtime_error("Negative scene color");
    }
    if (reflectance && (color.x > 1 || color.y > 1 || color.z > 1)) {
        throw std::runtime_error("Albedo exceeds one");
    }
    return color;
}

inline void check_length(Vec3 v, const char* message) {
    const float squared = dot(v, v);
    if (!(squared > 0) || !std::isfinite(squared)) {
        throw std::runtime_error(message);
    }
}

inline Camera read_camera(std::istream& input, int width, int height) {
    const Vec3 eye = read_vector(input);
    const Vec3 target = read_vector(input);
    const Vec3 up = read_vector(input);
    float fov = 0;
    input >> fov;
    if (!input || !(fov > 0 && fov < 180)) {
        throw std::runtime_error("Invalid vertical field of view");
    }

    check_length(target - eye, "Invalid eye and target");
    const Vec3 forward = normalize(target - eye);
    const Vec3 horizontal = cross(target - eye, up);
    check_length(horizontal, "Camera up vector must not be parallel to view direction");
    const Vec3 right = normalize(horizontal);
    const Vec3 down = cross(forward, right);
    constexpr double half_radians_per_degree = 3.141592653589793 / 360.0;
    const auto step = static_cast<float>(2.0 * std::tan(fov * half_radians_per_degree) / height);
    const Vec3 step_x = right * step;
    const Vec3 step_y = down * step;
    const Vec3 corner = forward - step_x * (0.5f * width) - step_y * (0.5f * height);
    return {corner, step_x, step_y, eye};
}

inline Primitive read_object(std::istream& input, bool sphere) {
    Primitive object{};
    object.a = read_vector(input);
    if (sphere) {
        input >> object.radius;
        const float squared = object.radius * object.radius;
        if (!input || object.radius <= 0 || !(squared > 0) || !std::isfinite(squared)) {
            throw std::runtime_error("Invalid sphere radius");
        }
    } else {
        object.b = read_vector(input);
        object.c = read_vector(input);
        check_length(cross(object.b - object.a, object.c - object.a), "Invalid triangle");
    }
    object.albedo = read_color(input, true);
    object.emission = read_color(input);
    return object;
}

inline SceneView read_scene(std::istream& input, int width, int height, Geometry& storage) {
    SceneView scene{};
    scene.camera = read_camera(input, width, height);
    scene.horizon = read_color(input);
    scene.zenith = read_color(input);
    int ground = 0;
    input >> ground;
    if (!input || (ground != 0 && ground != 1)) {
        throw std::runtime_error("Invalid ground flag");
    }
    scene.ground = ground == 1;
    scene.ground_albedo = read_color(input, true);

    int spheres = 0;
    int triangles = 0;
    input >> spheres >> triangles;
    constexpr int max_count = 100000;
    if (!input || spheres < 0 || spheres > max_count || triangles < 0 || triangles > max_count) {
        throw std::runtime_error("Invalid primitive count");
    }
    storage.objects.clear();
    storage.objects.reserve(spheres + triangles);
    for (int i = 0; i < spheres + triangles; ++i) {
        storage.objects.push_back(read_object(input, i < spheres));
    }
    input >> std::ws;
    if (!input.eof()) {
        throw std::runtime_error("Unexpected trailing scene data");
    }
    storage.build();
    scene.nodes = storage.nodes.data();
    scene.objects = storage.objects.data();
    scene.node_count = static_cast<int>(storage.nodes.size());
    return scene;
}

}  // namespace hiphpclib::render_detail
