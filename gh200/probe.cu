#include <cuda_runtime.h>
#include <cstdio>
#include <initializer_list>
#include <cstdlib>
#include <cstring>
#define OK(x) do{auto err=(x);if(err!=cudaSuccess){fprintf(stderr,"%s: %s\n",#x,cudaGetErrorString(err));exit(1);}}while(0)
#define GET(x) OK(cudaDeviceGetAttribute(&a,cudaDevAttr##x,0));printf(#x " %d\n",a)
constexpr size_t bytes=512ULL<<20;
__global__ void read_all(const uint4 *p,unsigned *dst) {
    unsigned sum=0, id=threadIdx.x+blockIdx.x*blockDim.x;
    for(unsigned i=id;i<bytes/16;i+=gridDim.x*blockDim.x){
        uint4 x=p[i]; sum+=x.x+x.y+x.z+x.w;
    }
    dst[id]=sum;
}
void measure(const char *name,void *p,unsigned *dst){
    cudaEvent_t s,e; OK(cudaEventCreate(&s));OK(cudaEventCreate(&e));
    for(int k:{1,16}){
        OK(cudaEventRecord(s));
        for(int i=0;i<k;i++)read_all<<<1024,256>>>((uint4*)p,dst);
        OK(cudaEventRecord(e)); OK(cudaEventSynchronize(e)); float t; OK(cudaEventElapsedTime(&t,s,e));
        unsigned v; OK(cudaMemcpy(&v,dst,4,cudaMemcpyDeviceToHost)); if(v!=0x01010101u*512u)abort();
        printf("%s x%d %.3f ms/read %.2f GB/s\n",name,k,t/k,k*bytes/1.e6/t);
    }
}
int main(){
    int a; GET(ComputeCapabilityMajor); GET(ComputeCapabilityMinor); GET(Integrated); GET(UnifiedAddressing);
    GET(CanMapHostMemory); GET(ManagedMemory); GET(ConcurrentManagedAccess); GET(DirectManagedMemAccessFromHost);
    GET(HostNativeAtomicSupported); GET(PageableMemoryAccessUsesHostPageTables); GET(PageableMemoryAccess);
    unsigned *dst;OK(cudaMalloc(&dst,1<<20)); void *p;
    OK(cudaMalloc(&p,bytes));OK(cudaMemset(p,1,bytes));measure("cudaMalloc",p,dst);OK(cudaFree(p));
    OK(cudaMallocHost(&p,bytes));memset(p,1,bytes);measure("pinned",p,dst);OK(cudaFreeHost(p));
    if(a){p=malloc(bytes);memset(p,1,bytes);measure("malloc",p,dst);free(p);}
    int m;OK(cudaDeviceGetAttribute(&m,cudaDevAttrManagedMemory,0));
    if(m){OK(cudaMallocManaged(&p,bytes));memset(p,1,bytes);measure("managed-CPU-touched",p,dst);
    #if CUDART_VERSION >= 13000
        cudaMemLocation loc{cudaMemLocationTypeDevice,0}; OK(cudaMemPrefetchAsync(p,bytes,loc,0));
#else
        OK(cudaMemPrefetchAsync(p,bytes,0));
#endif
        OK(cudaDeviceSynchronize());measure("managed-prefetch-GPU",p,dst);OK(cudaFree(p));}
}
