// 在 Apple 系统框架上执行现有 NAFNet 前向图。所有权重、中间张量和输出均为 FP32。
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <MetalPerformanceShadersGraph/MetalPerformanceShadersGraph.h>
#include <cstdio>
#include <unistd.h>
#include "shadow_quantize.h"

struct WeightBuffer {
    const void *bytes;
    size_t size;
};

@interface NAFGraph : NSObject
@property(nonatomic, strong) MPSGraph *graph;
@property(nonatomic, strong) MPSGraphDevice *device;
@property(nonatomic, strong) id<MTLCommandQueue> queue;
@property(nonatomic, strong) MPSGraphTensor *input;
@property(nonatomic, strong) MPSGraphTensor *output;
@property(nonatomic) NSUInteger edge;
@end

@implementation NAFGraph
@end

static void invalid(NSString *message) {
    [NSException raise:NSInvalidArgumentException format:@"%@", message];
}

static void describe(NSException *exception, char *error, size_t capacity) {
    if (capacity) {
        std::snprintf(error, capacity, "%s", exception.reason.UTF8String ?: "MPSGraph error");
    }
}

static MPSGraphTensor *constant(MPSGraph *g, NSDictionary *step,
                                const WeightBuffer *weights, size_t count) {
    NSUInteger index = [step[@"buffer"] unsignedIntegerValue];
    if (index >= count || !weights[index].bytes) {
        invalid(@"Missing NAFNet weights");
    }
    NSArray<NSNumber *> *shape = step[@"shape"];
    size_t bytes = sizeof(float);
    for (NSNumber *dimension in shape) {
        size_t length = dimension.unsignedIntegerValue;
        if (!length || length > weights[index].size / bytes) {
            invalid(@"Invalid NAFNet weight shape");
        }
        bytes *= length;
    }
    if (shape.count != 4 || bytes != weights[index].size) {
        invalid(@"Invalid NAFNet weight size");
    }
    // 图拥有独立常量，建图返回后即可释放调用方的 CPU 张量。
    NSData *data = [NSData dataWithBytes:weights[index].bytes length:bytes];
    return [g constantWithData:data shape:shape dataType:MPSDataTypeFloat32];
}

static MPSGraphTensor *operation(NAFGraph *session, NSDictionary *step,
                                 NSArray<MPSGraphTensor *> *nodes,
                                 const WeightBuffer *weights, size_t count) {
    MPSGraph *g = session.graph;
    NSString *op = step[@"op"];
    if ([op isEqualToString:@"input"]) {
        return session.input;
    }
    if ([op isEqualToString:@"weight"]) {
        return constant(g, step, weights, count);
    }
    MPSGraphTensor *x = nodes[[step[@"x"] unsignedIntegerValue]];
    if ([op isEqualToString:@"conv"]) {
        NSUInteger stride = [step[@"stride"] unsignedIntegerValue];
        NSUInteger pad = [step[@"padding"] unsignedIntegerValue];
        MPSGraphConvolution2DOpDescriptor *desc = [MPSGraphConvolution2DOpDescriptor
            descriptorWithStrideInX:stride strideInY:stride dilationRateInX:1 dilationRateInY:1
            groups:[step[@"groups"] unsignedIntegerValue] paddingLeft:pad paddingRight:pad
            paddingTop:pad paddingBottom:pad paddingStyle:MPSGraphPaddingStyleExplicit
            dataLayout:MPSGraphTensorNamedDataLayoutNHWC weightsLayout:MPSGraphTensorNamedDataLayoutOIHW];
        return [g convolution2DWithSourceTensor:x weightsTensor:nodes[[step[@"weight"] unsignedIntegerValue]]
                                     descriptor:desc name:nil];
    }
    if ([op isEqualToString:@"norm"]) {
        NSArray *axes = @[@3];
        MPSGraphTensor *mean = [g meanOfTensor:x axes:axes name:nil];
        MPSGraphTensor *variance = [g varianceOfTensor:x meanTensor:mean axes:axes name:nil];
        return [g normalizationWithTensor:x meanTensor:mean varianceTensor:variance
                 gammaTensor:nodes[[step[@"scale"] unsignedIntegerValue]]
                  betaTensor:nodes[[step[@"bias"] unsignedIntegerValue]] epsilon:[step[@"eps"] floatValue] name:nil];
    }
    if ([op isEqualToString:@"gate"]) {
        NSInteger channels = x.shape.lastObject.integerValue / 2;
        MPSGraphTensor *a = [g sliceTensor:x dimension:3 start:0 length:channels name:nil];
        MPSGraphTensor *b = [g sliceTensor:x dimension:3 start:channels length:channels name:nil];
        return [g multiplicationWithPrimaryTensor:a secondaryTensor:b name:nil];
    }
    if ([op isEqualToString:@"average"]) {
        return [g meanOfTensor:x axes:@[@1, @2] name:nil];
    }
    if ([op isEqualToString:@"shuffle"]) {
        return [g depthToSpace2DTensor:x widthAxis:2 heightAxis:1 depthAxis:3
                            blockSize:[step[@"factor"] unsignedIntegerValue] usePixelShuffleOrder:YES name:nil];
    }
    if ([op isEqualToString:@"add"]) {
        return [g additionWithPrimaryTensor:x secondaryTensor:nodes[[step[@"y"] unsignedIntegerValue]] name:nil];
    }
    if ([op isEqualToString:@"multiply"]) {
        return [g multiplicationWithPrimaryTensor:x secondaryTensor:nodes[[step[@"y"] unsignedIntegerValue]] name:nil];
    }
    invalid(@"Unsupported NAFNet graph operation");
    return nil;
}

extern "C" void *naf_graph_create(const char *plan, const WeightBuffer *weights, size_t count,
                                  int edge, char *error, size_t capacity) {
    @autoreleasepool {
        @try {
            NSData *json = [[NSString stringWithUTF8String:plan] dataUsingEncoding:NSUTF8StringEncoding];
            NSDictionary *description = [NSJSONSerialization JSONObjectWithData:json options:0 error:nil];
            id<MTLDevice> metal = MTLCreateSystemDefaultDevice();
            if (!metal || !description || edge <= 0) {
                invalid(@"Metal device or NAFNet graph unavailable");
            }
            NAFGraph *session = [NAFGraph new];
            session.device = [MPSGraphDevice deviceWithMTLDevice:metal];
            session.queue = [metal newCommandQueue];
            session.graph = [MPSGraph new];
            session.edge = edge;
            NSArray *shape = @[@1, @(edge), @(edge), @3];
            session.input = [session.graph placeholderWithShape:shape dataType:MPSDataTypeFloat32 name:@"rgb"];
            NSMutableArray *nodes = [NSMutableArray array];
            for (NSDictionary *step in description[@"nodes"]) {
                [nodes addObject:operation(session, step, nodes, weights, count)];
            }
            session.output = nodes[[description[@"output"] unsignedIntegerValue]];
            if (!session.queue || ![session.output.shape isEqualToArray:shape]) {
                invalid(@"Invalid NAFNet output shape or command queue");
            }
            return (__bridge_retained void *)session;
        } @catch (NSException *exception) {
            describe(exception, error, capacity);
            return nullptr;
        }
    }
}

extern "C" bool naf_graph_predict(void *handle, const float *input, float *output, size_t bytes,
                                  char *error, size_t capacity) {
    @autoreleasepool {
        @try {
            NAFGraph *session = (__bridge NAFGraph *)handle;
            if (!session || !input || !output || bytes != session.edge * session.edge * 3 * sizeof(float)) {
                invalid(@"Invalid NAFNet RGB tile");
            }
            NSData *data = [NSData dataWithBytesNoCopy:(void *)input length:bytes freeWhenDone:NO];
            MPSGraphTensorData *feed = [[MPSGraphTensorData alloc] initWithDevice:session.device data:data
                                    shape:session.input.shape dataType:MPSDataTypeFloat32];
            NSDictionary *results = [session.graph runWithMTLCommandQueue:session.queue
                feeds:@{session.input:feed} targetTensors:@[session.output] targetOperations:nil];
            MPSGraphTensorData *result = results[session.output];
            MPSNDArray *array = result.mpsndarray;
            if (!array || ![result.shape isEqualToArray:session.input.shape]) {
                invalid(@"MPSGraph did not return the complete RGB tile");
            }
            [array readBytes:output strideBytes:nil];
            return true;
        } @catch (NSException *exception) {
            describe(exception, error, capacity);
            return false;
        }
    }
}

extern "C" void naf_graph_destroy(void *handle) {
    @autoreleasepool {
        if (handle) {
            CFBridgingRelease(handle);
        }
    }
}

// 用统一内存直接访问 NumPy／mmap 的连续条带。缓冲区须按系统页对齐；
// 传给内核的偏移和线程数仍严格限制在调用方拥有的像素范围内。
static id<MTLBuffer> wrapPixels(id<MTLDevice> device, const void *ptr, size_t length, uint32_t &offset) {
    size_t page = (size_t)getpagesize();
    uintptr_t address = (uintptr_t)ptr;
    offset = (uint32_t)(address % page);
    size_t size = ((offset + length + page - 1) / page) * page;
    return [device newBufferWithBytesNoCopy:(void *)(address - offset)
                                     length:size options:MTLResourceStorageModeShared deallocator:nil];
}

extern "C" bool sb_shadow_rgb8(const void *pixels, void *output, uint32_t width, uint32_t height,
                              char *error, size_t capacity) {
    size_t count = (size_t)width * height;
    if (!pixels || !output || width <= 20 || height <= 20 || count > (1u << 22)) return false;
    @autoreleasepool {
        @try {
            static NSArray<id<MTLComputePipelineState>> *kernels;
            static id<MTLCommandQueue> queue;
            static NSString *failure;
            static dispatch_once_t once;
            dispatch_once(&once, ^{
                id<MTLDevice> device = MTLCreateSystemDefaultDevice();
                NSError *err = nil;
                id<MTLLibrary> lib = [device newLibraryWithSource:@(shadowSource) options:nil error:&err];
                NSMutableArray *compiled = [NSMutableArray array];
                for (NSString *name in @[@"average5", @"spreadX", @"candidates", @"sumX", @"finish8"]) {
                    id<MTLFunction> fn = [lib newFunctionWithName:name];
                    id<MTLComputePipelineState> state = fn ? [device newComputePipelineStateWithFunction:fn error:&err] : nil;
                    if (!state) {
                        failure = err.localizedDescription ?: @"Metal kernel unavailable";
                        return;
                    }
                    [compiled addObject:state];
                }
                kernels = [compiled copy];
                queue = [device newCommandQueue];
            });
            if (failure) {
                if (capacity) std::snprintf(error, capacity, "%s", failure.UTF8String);
                return false;
            }
            if (!queue) return false;
            uint32_t cfg[] = {width, height, 0, 0};
            id<MTLDevice> device = queue.device;
            id<MTLBuffer> src = wrapPixels(device, pixels, count * 6, cfg[2]);
            id<MTLBuffer> dst = wrapPixels(device, output, count * 3, cfg[3]);
            if (!src || !dst || (cfg[2] & 1)) return false;
            cfg[2] /= 2;
            // 每个中间像素 8 字节；水平累加开始后复用均值缓冲。
            auto scratch = [&]() { return [device newBufferWithLength:count * 8 options:MTLResourceStorageModePrivate]; };
            id<MTLBuffer> mean = scratch(), low = scratch(), high = scratch(), fields = scratch(), steps = scratch();
            if (!mean || !low || !high || !fields || !steps) return false;
            id<MTLCommandBuffer> cmd = [queue commandBuffer];
            if (!cmd) return false;
            auto dispatch = [&](NSUInteger n, NSArray<id<MTLBuffer>> *buffers) {
                id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
                if (!enc) invalid(@"Metal command encoder unavailable");
                [enc setComputePipelineState:kernels[n]];
                NSUInteger index = 0;
                for (id<MTLBuffer> buffer in buffers) [enc setBuffer:buffer offset:0 atIndex:index++];
                [enc setBytes:cfg length:sizeof(cfg) atIndex:index];
                [enc dispatchThreads:MTLSizeMake(count, 1, 1)
               threadsPerThreadgroup:MTLSizeMake(MIN((NSUInteger)256, kernels[n].maxTotalThreadsPerThreadgroup), 1, 1)];
                [enc endEncoding];
            };
            dispatch(0, @[src, mean]);
            dispatch(1, @[mean, low, high]);
            dispatch(2, @[src, mean, low, high, fields, steps]);
            dispatch(3, @[fields, mean]);
            dispatch(4, @[src, mean, steps, dst]);
            [cmd commit];
            [cmd waitUntilCompleted];
            return cmd.status == MTLCommandBufferStatusCompleted;
        } @catch (NSException *exception) {
            describe(exception, error, capacity);
            return false;
        }
    }
}

// 直接在整数域混合 RGB16 端点。编译失败或显卡资源不足时由调用端保留 CPU 路径。
extern "C" bool sb_lut_mix(const void *base, const void *styled, void *output,
                           size_t count, unsigned strength, bool highByte) {
    if (!base || !styled || !output || !count || count > (1u << 25) || strength > 100) {
        return false;
    }
    @autoreleasepool {
        @try {
            static id<MTLComputePipelineState> state = nil;
            static id<MTLCommandQueue> queue = nil;
            static dispatch_once_t once;
            dispatch_once(&once, ^{
                id<MTLDevice> device = MTLCreateSystemDefaultDevice();
                NSString *source = @"#include <metal_stdlib>\n"
                    "using namespace metal;\n"
                    "kernel void mix_rgb(device const ushort *a [[buffer(0)]], "
                    "device const ushort *b [[buffer(1)]], device uchar *out [[buffer(2)]], "
                    "constant uint *cfg [[buffer(3)]], uint i [[thread_position_in_grid]]) {"
                    " uint v = (uint(a[i + cfg[2]]) * (100u - cfg[0]) + uint(b[i + cfg[3]]) * cfg[0] + 50u) / 100u;"
                    " if (cfg[1]) out[i + cfg[4]] = uchar(v >> 8);"
                    " else {out[2*i+cfg[4]] = uchar(v & 255); out[2*i+cfg[4]+1] = uchar(v >> 8);}"
                    "}";
                id<MTLLibrary> lib = [device newLibraryWithSource:source options:nil error:nil];
                id<MTLFunction> function = [lib newFunctionWithName:@"mix_rgb"];
                if (function) {
                    state = [device newComputePipelineStateWithFunction:function error:nil];
                    queue = [device newCommandQueue];
                }
            });
            if (!state || !queue) return false;
            id<MTLDevice> device = queue.device;
            const size_t length = count * sizeof(uint16_t);
            const size_t outLength = highByte ? count : length;
            uint32_t cfg[] = {strength, highByte ? 1u : 0u, 0, 0, 0};
            id<MTLBuffer> a = wrapPixels(device, base, length, cfg[2]);
            id<MTLBuffer> b = wrapPixels(device, styled, length, cfg[3]);
            id<MTLBuffer> result = wrapPixels(device, output, outLength, cfg[4]);
            if (!a || !b || !result) return false;
            if ((cfg[2] & 1) || (cfg[3] & 1)) return false;
            cfg[2] /= 2;
            cfg[3] /= 2;
            id<MTLCommandBuffer> cmd = [queue commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
            if (!enc) return false;
            [enc setComputePipelineState:state];
            [enc setBuffer:a offset:0 atIndex:0];
            [enc setBuffer:b offset:0 atIndex:1];
            [enc setBuffer:result offset:0 atIndex:2];
            [enc setBytes:cfg length:sizeof(cfg) atIndex:3];
            [enc dispatchThreads:MTLSizeMake(count, 1, 1)
           threadsPerThreadgroup:MTLSizeMake(MIN((NSUInteger)256, state.maxTotalThreadsPerThreadgroup), 1, 1)];
            [enc endEncoding];
            [cmd commit];
            [cmd waitUntilCompleted];
            if (cmd.status != MTLCommandBufferStatusCompleted) return false;
            return true;
        } @catch (NSException *exception) {
            return false;
        }
    }
}
