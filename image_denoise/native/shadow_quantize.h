// 与 shadow_chroma._rgb8 的暗部联合舍入逐像素对应。工作缓冲区按条带分配。
// 所有除数为奇数，均值可用定点计算。边缘延拓与 OpenCV BORDER_REFLECT_101 相同。
static const char *shadowSource = R"METAL(
#include <metal_stdlib>
using namespace metal;

inline int reflect101(int i, int length) {
    return i < 0 ? -i : i >= length ? 2 * length - 2 - i : i;
}

inline int3 readRGB(device const ushort *src, uint i) {
    return int3(src[3*i], src[3*i+1], src[3*i+2]);
}

kernel void average5(device const ushort *original [[buffer(0)]],
                     device ushort4 *mean [[buffer(1)]],
                     constant uint4 &params [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    const int width = params.x, height = params.y;
    const int x = i % width, y = i / width;
    device const ushort *src = original + params.z;
    int3 sum = 0;
    for (int dy = -2; dy <= 2; ++dy) {
        int row = reflect101(y + dy, height) * width;
        for (int dx = -2; dx <= 2; ++dx) {
            sum += readRGB(src, row + reflect101(x + dx, width));
        }
    }
    int3 value = (sum + 12) / 25;
    mean[i] = ushort4(ushort3(value), ushort(abs(int(src[3*i+1]) - value.g)));
}

kernel void spreadX(device const ushort4 *mean [[buffer(0)]],
                    device ushort4 *low [[buffer(1)]], device ushort4 *high [[buffer(2)]],
                    constant uint4 &params [[buffer(3)]], uint i [[thread_position_in_grid]]) {
    int width = params.x, x = i % width;
    ushort4 a = mean[i], b = a;
    for (int dx = max(-4, -x); dx <= min(4, width - x - 1); ++dx) {
        ushort4 v = mean[int(i) + dx];
        a.xyz = min(a.xyz, v.xyz);
        b.xyz = max(b.xyz, v.xyz);
        if (abs(dx) <= 2) b.w = max(b.w, v.w);
    }
    low[i] = a;
    high[i] = b;
}

kernel void candidates(device const ushort *original [[buffer(0)]], device const ushort4 *mean [[buffer(1)]],
                       device const ushort4 *low [[buffer(2)]], device const ushort4 *high [[buffer(3)]],
                       device short4 *fields [[buffer(4)]], device short4 *steps [[buffer(5)]],
                       constant uint4 &params [[buffer(6)]], uint i [[thread_position_in_grid]]) {
    int width = params.x, height = params.y, y = i / width;
    int3 center = int3(mean[i].xyz);
    int3 pixel = readRGB(original + params.z, i);
    int3 error = pixel - ((pixel + 128) / 257) * 257;
    int lo = min(min(error.r, error.g), error.b), hi = max(max(error.r, error.g), error.b);
    int total = error.r + error.g + error.b;
    int up = 7 * hi - total, down = total - 7 * lo;
    int gain = max(up, down) - 3 * 257;
    int3 step = 0;
    if (gain > 0 && up != down && center.g >= 4*257 && center.g <= 58*257 &&
            max(abs(center.r - center.g), abs(center.b - center.g)) < 12*257) {
        ushort3 a = ushort3(center), b = a;
        ushort grain = 0;
        for (int dy = max(-4, -y); dy <= min(4, height - y - 1); ++dy) {
            int row = int(i) + dy * width;
            a = min(a, low[row].xyz);
            b = max(b, high[row].xyz);
            if (abs(dy) <= 2) grain = max(grain, high[row].w);
        }
        if (grain > 128 && all((b - a) <= ushort3(514))) {
            step = up > down ? select(int3(0), int3(1), error == hi) :
                               select(int3(0), int3(-1), error == lo);
        }
    }
    fields[i] = short4(short3(step * 257 - error), short(hi - lo));
    steps[i] = short4(short3(step), short(gain));
}

kernel void sumX(device const short4 *fields [[buffer(0)]], device short4 *horizontal [[buffer(1)]],
                 constant uint4 &params [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    int width = params.x, x = i % width;
    int4 total = 0;
    for (int dx = -20; dx <= 20; ++dx) total += int4(fields[i - x + reflect101(x + dx, width)]);
    horizontal[i] = short4(total);
}

kernel void finish8(device const ushort *original [[buffer(0)]], device const short4 *horizontal [[buffer(1)]],
                    device const short4 *steps [[buffer(2)]], device uchar *output [[buffer(3)]],
                    constant uint4 &params [[buffer(4)]], uint i [[thread_position_in_grid]]) {
    int width = params.x, height = params.y, x = i % width, y = i / width;
    int3 pixel = (readRGB(original + params.z, i) + 128) / 257;
    int3 step = int3(steps[i].xyz);
    if (any(step != 0)) {
        int4 total = 0;
        for (int dy = -20; dy <= 20; ++dy) total += int4(horizontal[reflect101(y+dy, height) * width + x]);
        int4 mean = int4((abs(total) + 840u) / 1681u);
        mean = select(mean, -mean, total < 0);
        int gain = int(steps[i].w) - 8 * max(0, 112 - mean.w);
        int3 penalty = 12 * max(int3(0), mean.xyz * step - 20);
        pixel += select(int3(0), step, gain > penalty);
    }
    output[params.w + 3*i] = uchar(pixel.r);
    output[params.w + 3*i+1] = uchar(pixel.g);
    output[params.w + 3*i+2] = uchar(pixel.b);
}
)METAL";
