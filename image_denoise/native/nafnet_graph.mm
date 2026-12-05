// 在 Apple 系统框架上执行现有 NAFNet 前向图。所有权重、中间张量和输出均为 FP32。
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <MetalPerformanceShadersGraph/MetalPerformanceShadersGraph.h>
#include <cstdio>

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
