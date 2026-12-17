#pragma once

#include "custom_scene.hpp"

#include <algorithm>
#include <vector>

namespace hiphpclib::render_detail {

inline Vec3 lower_corner(Vec3 a, Vec3 b) {
    return {std::min(a.x, b.x), std::min(a.y, b.y), std::min(a.z, b.z)};
}

inline Vec3 upper_corner(Vec3 a, Vec3 b) {
    return {std::max(a.x, b.x), std::max(a.y, b.y), std::max(a.z, b.z)};
}

inline Bounds bounds_of(const Primitive& object) {
    if (object.is_sphere()) {
        const Vec3 delta{object.radius, object.radius, object.radius};
        return {object.a - delta, object.a + delta};
    }
    return {
        lower_corner(object.a, lower_corner(object.b, object.c)),
        upper_corner(object.a, upper_corner(object.b, object.c))
    };
}

inline Vec3 longest_axis(const Bounds& bounds) {
    const Vec3 size = bounds.upper - bounds.lower;
    if (size.x >= size.y && size.x >= size.z) {
        return {1.0f, 0.0f, 0.0f};
    }
    if (size.y >= size.z) {
        return {0.0f, 1.0f, 0.0f};
    }
    return {0.0f, 0.0f, 1.0f};
}

inline double projected_center(const Primitive& object, Vec3 axis) {
    if (object.is_sphere()) {
        return dot(object.a, axis);
    }
    const double a = dot(object.a, axis);
    const double b = dot(object.b, axis);
    const double c = dot(object.c, axis);
    return (a + b + c) / 3.0;
}

// Build once per preparation on the host. Splitting at the median bounds
// the recursion depth even for coincident centers. Traversal has no stack.
struct Geometry {
    std::vector<Primitive> objects;
    std::vector<Node> nodes;

    void build() {
        nodes.clear();
        if (!objects.empty()) {
            append_subtree(0, static_cast<int>(objects.size()));
        }
    }

private:
    Bounds range_bounds(int first, int end) const {
        Bounds bounds = bounds_of(objects[first]);
        for (int i = first + 1; i < end; ++i) {
            const Bounds other = bounds_of(objects[i]);
            bounds.lower = lower_corner(bounds.lower, other.lower);
            bounds.upper = upper_corner(bounds.upper, other.upper);
        }

        // Include rays on the edge of a flat triangle's box despite fp32 rounding.
        constexpr Vec3 padding{surface_offset, surface_offset, surface_offset};
        return {bounds.lower - padding, bounds.upper + padding};
    }

    void append_subtree(int first, int end) {
        constexpr int leaf_size = 4;
        const int index = static_cast<int>(nodes.size());
        const Bounds bounds = range_bounds(first, end);
        if (end - first <= leaf_size) {
            nodes.push_back({bounds, index + 1, first, end - first});
            return;
        }

        nodes.push_back({bounds, 0, 0, 0});
        const Vec3 axis = longest_axis(bounds);
        const auto before = [axis](const Primitive& a, const Primitive& b) {
            return projected_center(a, axis) < projected_center(b, axis);
        };
        std::stable_sort(objects.begin() + first, objects.begin() + end, before);
        const int middle = first + (end - first) / 2;
        append_subtree(first, middle);
        append_subtree(middle, end);
        nodes[index].escape = static_cast<int>(nodes.size());
    }
};

}  // namespace hiphpclib::render_detail
