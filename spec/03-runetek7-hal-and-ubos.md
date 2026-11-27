# RuneTek 7 Deferred Render HAL, `0xC0` Functors & `std140` UBO Specification

Clean-room architectural specification paired with [`runetek7-functors.json`](runetek7-functors.json), [`runetek7-ubos.json`](runetek7-ubos.json), and [`../include/freerunescape.h`](../include/freerunescape.h).

## Part I — OpenGL/CGL HAL & Apple Silicon Metal/MoltenVK Blueprint

Clean-room architectural specification derived from static function-level analysis of `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`).

## 1. Observed Runtime & Linkage Posture

- **Architecture**: `x86_64` only (runs under Rosetta 2 on Apple Silicon; detects translation via `sysctl.proc_translated` and probes `"M1"` / `"NXT-OSX"` host strings).
- **Graphics linkage**: Links `OpenGL.framework`, `CoreVideo.framework` (`CVOpenGLTextureCacheCreate`, `CVOpenGLTextureCacheCreateTextureFromImage`, `CVOpenGLTextureGetName`, `CVOpenGLTextureGetTarget`, `kCVPixelBufferOpenGLCompatibilityKey`), `AppKit` (`NSOpenGLContext`, `NSOpenGLPixelFormat`), and dynamically resolves `2,593` `gl*` entry points via statically linked **GLEW** (`_glewExperimental = 1`).
- **Zero Metal / Vulkan / MoltenVK linkage**: Neither `Metal.framework`, `MetalKit`, `QuartzCore` `CAMetalLayer`, nor `libMoltenVK` is imported.

## 2. Function-Level Call Graph & Verified Mechanisms

### 2.1 Render Thread & Command-Buffer Loop (`0x100fa0f20`, `"Deferred Render"`)

Observed behavior in `fn_100fa0f20` (`size=0x9c0`):

1. Names the OS worker thread `"Deferred Render"` and configures thread-local slab allocators (`4 B` through `16,384 B`).
2. Registers the context and calls **`fn_100f78cc0`** (`ImmediateRenderContext_OGL_CGL` initialization).
3. Allocates a `0x18138`-byte render-state block stored at `this + 0x1140`.
4. Executes the per-frame command replay loop while `(this + 0xdd8) & 1`:
   - Pulls the next queued frame packet into `*(this + 0xf58)` via virtual queue method `(*(this + 0xf48))->vtable[3]()` (offset `+0x18`).
   - Locks/makes current the CGL context (`0x100f8cdd0`).
   - **GPU fence sync**: If `deviceCaps + 0xf9 == 1` (`GL_ARB_sync`), awaits frame sync handle `*(frame + 0x80)` with `glWaitSync(sync, 0, 0xffffffffffffffff)` (`GL_TIMEOUT_IGNORED`), then cleans up via `glIsSync` / `glDeleteSync`; otherwise falls back to `glFlush()`.
   - **Command replay**: Iterates fixed **`0xC0`-byte (`192 B`)** command records in `[frame+0x50, frame+0x58)`, invoking `(*(fn_ptr)record[0])(record + 0x10)` for each recorded HAL command.
   - **Swap / present**: When `*(this + 0xdd9) == 1`, sends Objective-C message `[m_nsContext flushBuffer]` via `objc_msgSend`.
   - **Unlock**: Calls `_CGLUnlockContext([m_nsContext CGLContextObj])`, flushes if executing off-primary thread, and recycles the frame slot via `vtable[4]()` (offset `+0x20`).
5. On teardown, explicitly validates and deletes the default VAO (`*(this + 0xc0)`) via `glIsVertexArray` / `glBindVertexArray` / `glDeleteVertexArrays`.

**Key architectural insight for migration**: RuneTek 7 ALREADY decouples game-thread submission from GPU execution via a `0xC0`-byte command-functor stream ("Deferred Render"). A Metal/MoltenVK HAL does not need to redesign the game loop—only replace the `ImmediateRenderContext` backend implementation and command-functor targets.

### 2.2 CGL Context & Pixel Format Initialization (`0x100f78cc0`)

Source anchors: `runetek/libs/hal/render/context/OGL/ImmediateRenderContext_OGL_CGL.cpp` (assert lines `0x45`, `0x51`) and `ImmediateRenderContext_OGL.cpp`.

Exact `NSOpenGLPixelFormatAttribute` array constructed on the stack (`fn_100f78cc0`):

| Attribute Constant | Hex / Dec | Value | Meaning |
|---|---|---|---|
| `NSOpenGLPFAAccelerated` | `0x49` (73) | flag | Require hardware GPU renderer |
| `NSOpenGLPFANoRecovery` | `0x48` (72) | flag | Disable software fallback |
| `NSOpenGLPFADoubleBuffer` | `0x05` (5) | flag | Double-buffered swapchain |
| `NSOpenGLPFAColorSize` | `0x08` (8) | `params[4]` (u8) | Color buffer bit depth |
| `NSOpenGLPFADepthSize` | `0x0c` (12) | `params[5]` (u8) | Depth buffer bit depth |
| `NSOpenGLPFAStencilSize` | `0x0d` (13) | `params[6]` (u8) | Stencil buffer bit depth |
| `NSOpenGLPFAOpenGLProfile` | `0x63` (99) | **`0x3200`** | **`NSOpenGLProfileVersion3_2Core`** |
| Terminator | `0x00` | — | End of attribute list |

Initialization sequence verified in `fn_100f78cc0`:

1. Allocates `NSOpenGLPixelFormat` (`this + 0xdb8`) via `initWithAttributes:`.
2. If secondary/shared context flag `params[10] == 1`, retains primary `m_nsContext` from global render manager (`*(global + 0x1b0) + 0xdc0`) and passes it as `shareContext:`.
3. Allocates `NSOpenGLContext` (`this + 0xdb0`) via `initWithFormat:shareContext:`; fatal-asserts `m_nsContext != nullptr` (`"Failed to init CGL context"`).
4. Calls `[m_nsContext makeCurrentContext]`.
5. For primary context (`params[10] == 0`): sets `_glewExperimental = 1`, runs `glewInit()` (`0x101002b70`, fatal on error `"GLEW init error: %s"`), then executes **`dispatch_sync(dispatch_get_main_queue(), block)`** to bind the context to the AppKit `NSView`.
6. Queries `glGetIntegerv(GL_MAJOR_VERSION=0x821b)` and `glGetIntegerv(GL_MINOR_VERSION=0x821c)` (falling back to `glGetString(GL_VERSION=0x1f02)` + `strtol`), plus `GL_VENDOR (0x1f00)` and `GL_RENDERER (0x1f01)`.
7. Creates the `"BackBuffer"` render target wrapper, binds `glBindFramebuffer(GL_DRAW_FRAMEBUFFER=0x8ca9, fbo)`, and attaches `GL_BACK (0x405)` color and `GL_DEPTH_COMPONENT (0x1801)` depth targets.

### 2.3 GLSL Shader Preprocessor, UBOs & Compute Blockers (`0x100f60650`, `0x100f61e40`, `0x100c8cb50`, `0x100d3f790`)

- **GLSL Preamble Generator (`0x100f60650`, `ShaderUtils.cpp`)**:
  - Selects `#version` from `(major, minor)`: `130`, `140`, `150`, `330`, `400`, `410`, `420`, `430`, `440`, `450`, `460` (panics with `"Unsupported GLSL shader language version"` otherwise).
  - Unconditionally defines `#define OGL_BACKEND` and `#define ANGLE_BACKEND`, strips precision qualifiers (`lowp`/`mediump`/`highp`), and polyfills `fma()` for GLSL `< 400` and `textureGatherCompat()` when `GL_ARB_texture_gather` (`deviceCaps + 0xf0`) is absent.
  - Emits cross-backend buffer macros:
    - `UNIFORM_BUFFER_BEGIN(name)` -> `layout(std140) uniform name {`
    - `SSBO_BUFFER_BEGIN(name)` -> `layout (std430) buffer name {`
    - `SHADER_TYPE_COMPUTE` when stage == `GL_COMPUTE_SHADER (0x91b9)`.
  - Emits depth-range normalization macro `#define GetDepthInProjectionRange(x) (2.0 * (x) - 1.0)` (OpenGL `[-1, 1]` NDC Z convention; Metal/Vulkan use `[0, 1]`).
- **Program Link & Reflection (`0x100f61e40`)**:
  - Queries `glGetProgramiv` for `GL_LINK_STATUS (0x8b82)`, `GL_ACTIVE_ATTRIBUTES (0x8b85)`, `GL_ACTIVE_UNIFORMS (0x8b86)`, and `GL_ACTIVE_ATTRIBUTE_MAX_LENGTH (0x8b89)`.
  - On link failure, dumps line-numbered shader source under `-----VS-----`, `-----FS-----`, and `-----CS-----`.
- **Observed GLSL Uniform Buffer Catalog (25 named std140 UBOs)**:
  `BatchConsts`, `BilloardConsts`, `CausticsConsts`, `CubeMapBlendConsts`, `DebugConsts`, `GlobalEnvMappingConsts`, `IrradianceSHCoefs`, `ModelConsts`, `ParticleConsts`, `PlanarReflectionConsts`, `PointLightIndices`, `PointLightShadows`, `SkyBoxConsts`, `StippleCutoutConsts`, `Sunlight`, `SunlightShadows`, `TerrainConsts`, `VertexTransformData`, `ViewTransforms`, `WaterCommonConsts`, `WaterEmissiveConsts`, `WaterExtinctionFoamConsts`, `WaterNormalMapSamplingParams`, `WaterNormalMapTexCoordParams`, `WaterShaderConsts`.

## 3. Exact Blockers Freezing macOS on Legacy OpenGL 4.1

| Blocker | Observed Proof (VA / Symbol) | Why macOS CGL Cannot Support It |
|---|---|---|
| Core profile capped at 3.2/4.1 | `0x100f78cc0` requests `NSOpenGLProfileVersion3_2Core (0x3200)` | Apple froze macOS OpenGL at 4.1 (deprecated since macOS 10.14); zero GL 4.2–4.6 features exist |
| Compute Shaders (`GL_COMPUTE_SHADER`) | `0x100d3f790` (`AVG_LUMINANCE_FILTER_COMPUTE_DOWNSAMPLE_LOG_ENCODE`, `shared highp float gsLogLuminanceSamples[...]`, `layout(local_size_x = ...)`); `0x100f60650` (`0x91b9`) | Requires OpenGL 4.3 (`GL_ARB_compute_shader`) |
| Image Load/Store (`uimage2D` / `image2D`) | `0x100c8cb50` (`layout(r32ui) restrict uniform highp uimage2D uCausticsIntegerMap`); `0x100d3f790` (`layout(r32f/r16f) readonly/writeonly image2D`) | Requires OpenGL 4.2 (`GL_ARB_shader_image_load_store`) |
| Shader Storage Buffers (`std430` SSBOs) | `0x100f60650` (`SSBO_BUFFER_BEGIN` -> `layout (std430) buffer`) | Requires OpenGL 4.3 (`GL_ARB_shader_storage_buffer_object`) |
| Multi-context CGL lock / AppKit `flushBuffer` | `0x100fa0f20` (`CGLUnlockContext`, `flushBuffer`, `glWaitSync`); `0x100f78cc0` (`shareContext:`, `dispatch_sync`) | Implicit global GL state machine + cross-thread `CGLLockContext` serialization stalls Apple Silicon TBDR GPUs |
| `CVOpenGLTextureCache` video interop | Imports `CVOpenGLTextureCacheCreate*` | Deprecated OpenGL CoreVideo bridge; Metal requires `CVMetalTextureCacheCreate` |
| NDC depth convention `[-1, 1]` | `0x10110cd24` (`GetDepthInProjectionRange(x) = 2.0 * x - 1.0`) | Metal / Vulkan use `[0, 1]` NDC Z; must override macro + projection matrix |

## 4. Clean-Room Apple Silicon Metal / MoltenVK HAL Blueprint

Because RuneTek 7 already isolates rendering behind `ImmediateRenderContext` + a `0xC0`-byte `"Deferred Render"` command queue (`0x100fa0f20`) and already structures shaders around `std140` UBOs, `std430` SSBOs, and `UNIFORM_BUFFER_BEGIN` / `SSBO_BUFFER_BEGIN` macros (`0x100f60650`), a clean-room native Apple Silicon backend maps cleanly onto either **Metal (preferred)** or **Vulkan via MoltenVK**:

| RuneTek 7 HAL Primitive | Current CGL/OGL Implementation | Native Metal Replacement | MoltenVK / Vulkan Replacement |
|---|---|---|---|
| Surface & swapchain | `NSOpenGLView` + `NSOpenGLContext` (`flushBuffer`) | `CAMetalLayer` (`nextDrawable` + `presentDrawable:`) | `VK_EXT_metal_surface` + `VkSwapchainKHR` |
| Shared worker contexts | `initWithFormat:shareContext:` + `CGLLockContext` | Single `MTLDevice` + concurrent `MTLCommandBuffer`s (lock-free resource creation) | Single `VkDevice` + dedicated transfer/graphics queues |
| Frame sync (`glWaitSync`) | `GLsync` (`____glewWaitSync` / `glFlush`) | `MTLSharedEvent` / triple-buffered semaphore (`dispatch_semaphore_t`) | `VkFence` + `VkSemaphore` |
| Shader pipeline | Runtime GLSL 130–460 -> `glCompileShader`/`glLinkProgram` | Offline or runtime GLSL -> SPIR-V (`glslang`) -> MSL (`SPIRV-Cross`) -> `MTLLibrary` + `MTLRenderPipelineState` cache | GLSL -> SPIR-V (`VkShaderModule` + `VkPipelineCache`) |
| Depth range macro | `GetDepthInProjectionRange(x) = 2.0*x - 1.0` | Identity `(x)` + `MTLCullMode`/`MTLClipMode` `[0, 1]` | Identity `(x)` + `VK_EXT_depth_clip_control` or `[0, 1]` projection |
| 25 `std140` UBOs & `std430` SSBOs | `glBindBufferRange(GL_UNIFORM_BUFFER / GL_SHADER_STORAGE_BUFFER)` | Ring-buffered `MTLBuffer` (`MTLResourceStorageModeShared` on Apple Silicon UMA!) | `VkBuffer` (`VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | DEVICE_LOCAL_BIT` on UMA) |
| Compute & image load/store (`uCausticsIntegerMap`, `gsLogLuminanceSamples`) | Blocked on macOS OGL 4.1 | `MTLComputeCommandEncoder` + `MTLTextureUsageShaderRead | ShaderWrite` (`r32Uint`/`r16Float`/`r32Float`) + `threadgroup float` | `vkCmdDispatch` + `VkImageView` storage image (`VK_DESCRIPTOR_TYPE_STORAGE_IMAGE`) |
| Copy/downsample shaders (`textureColourDepth*CopyShader`) | 10 bespoke fullscreen quad GLSL shaders (`0x10110d0ae..0x10110d1bd`) | `MTLBlitCommandEncoder` or MSAA resolve attachments (`MTLStoreActionMultisampleResolve`) | `vkCmdBlitImage` / `vkCmdResolveImage` / render-pass resolve attachments |
| Video/media textures | `CVOpenGLTextureCacheCreate` | `CVMetalTextureCacheCreate` (zero-copy IOSurface) | `VK_EXT_external_memory_metal` / `IOSurface` import |

### Apple Silicon UMA Advantage
On Apple Silicon, unified memory eliminates CPU->GPU staging copies for the 25 per-frame `std140` UBOs (`ViewTransforms`, `ModelConsts`, `TerrainConsts`, `ParticleConsts`, `SunlightShadows`, etc.) when backed by triple-buffered `MTLResourceStorageModeShared` ring buffers, removing both Rosetta 2 x86_64 translation overhead and `CGLLockContext` main-thread/render-thread stalls.

---

## Part II — `0xC0` Deferred Render Functors & 25 `std140` UBO Layouts

Clean-room architectural specification derived from read-only static analysis of `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`). Companion machine-readable catalogs: [`runetek7-functors.json`](runetek7-functors.json) and [`runetek7-ubos.json`](runetek7-ubos.json).

---

## 1. Deferred Render `0xC0`-Byte Functor Stream Architecture

RuneTek 7 decouples game-thread rendering submission from OpenGL/CGL context execution through a double-queued stream of fixed-size **192-byte (`0xC0`)** inline command functors consumed by a dedicated worker thread named `"Deferred Render"`.

### 1.1 Thread Spawn, Queue Object & Frame Loop

| Component | VA | Size | Observed Responsibility |
|---|---|---|---|
| Thread Spawn & Queue Init | `0x100f7d960` | `0x310` | When `params[11] == 1` (deferred mode), allocates a `0x348`-byte ring queue object (`vtable 0x1011df198`, capacity 2 in-flight frames at `+0x318/+0x320`, mutexes/condvars at `+0x2A8/+0x2E8`), spawns `std::thread` running `fn_100fa0f20`, and spin-sleeps (500 ns intervals) until context-ready flag `ctx+0xDDB` is set. When `params[11] != 1`, initializes `ImmediateRenderContext_OGL_CGL` synchronously on the caller thread. |
| Render Thread Loop | `0x100fa0f20` | `0x9C0` | Names thread `"Deferred Render"`, installs thread-local slab allocators (`4 B`..`16,384 B`), initializes CGL via `fn_100f78cc0`, allocates the `0x18138`-byte render-state/telemetry block at `ctx+0x1140`, and loops while `ctx+0xDD8 & 1`. |
| Central `EnqueueCommand` Gateway | `0x100f7e5f0` | `0x1D0` | Routes every `0xC0`-byte functor from 183 call sites across 90 unique callers into direct execution, the active frame's lock-free vector, or the mutex-protected secondary queue. |
| `0xC0`-Stride Vector Growth | `0x100fa1a20` | `0x1F0` | Geometric growth reallocation for `[begin, end, cap)` vectors of `0xC0`-byte functors (16-byte aligned allocation via `0x1010028a0`), invoking each element's `+0xB0` move constructor and `+0xB8` destructor. |
| Queue Vtable | `0x1011df198` | 11 slots | Methods `0x100f9fcc0`, `0x100f9fd60`, `0x100f9fe70`, `0x100f9fff0` (`vtable[3]` `+0x18`: pop ready frame), `0x100fa0210` (`vtable[4]` `+0x20`: recycle finished frame), `0x100fa0220` (`vtable[5]` `+0x28`: acquire next writable frame), `0x100fa0240`, `0x100fa03c0`, `0x100fa0550`, `0x100fa0560`, `0x100fa0580`. |
| Shutdown Teardown Helper | `0x100fa3c30` | `0x190` | Tears down shader/buffer caches, validates/deletes default VAO (`ctx+0xC0`), and enqueues functor `#8` (`0x100f45190`, VAO cache purge) before thread exit. |

#### Per-Frame Replay Sequence (`fn_100fa0f20`)
1. **Dequeue**: Calls `queue->vtable[3]()` (`+0x18`) to obtain the next `FramePacket*` into `ctx+0xF58` (pumping `fn_100f7e7c0(ctx, 0)` while idle).
2. **Context Lock**: Locks and makes current the CGL context (`fn_100f8cdd0`).
3. **GPU Fence Wait**: Reads `GLsync` from `frame+0x80`. If non-null and `GL_ARB_sync` (`deviceCaps+0xF9 == 1`) is supported, waits via `glWaitSync(sync, 0, GL_TIMEOUT_IGNORED)` then cleans up via `glIsSync`/`glDeleteSync`; otherwise executes `glFlush()`.
4. **Command Stream Replay**: Iterates `[frame+0x50, frame+0x58)` in `0xC0`-byte (`24 * 8 B`) strides, calling `record->invoke(&record->payload, ctx)` for each command (checking `ctx+0xDD8 & 1` and `fn_100f7e7c0(ctx, 1)` between commands).
5. **Tombstone Mutex Release**: If any functor acquired the tombstone-table lock (`ctx+0x10A0`, tracked by flag `ctx+0x10E0`), releases it once at end-of-frame.
6. **Swap / Present**: If `ctx+0xDD9 == 1` (armed by functor `#51`), sends `[m_nsContext flushBuffer]`.
7. **Unlock & Recycle**: Calls `CGLUnlockContext([m_nsContext CGLContextObj])`, issues `glFlush()` when running off the main/owning thread, clears `ctx+0xF58`, and returns the frame slot via `queue->vtable[4]()` (`+0x20`).
8. **Shutdown Drain**: After exiting the main loop, signals/waits on two condition variables (`ctx+0xDE0/+0xE20` and `ctx+0xE58/+0xE98`), locks `ctx+0xF78`, executes and destroys every remaining functor in the secondary teardown queue `[ctx+0xF60, ctx+0xF68)`, tears down the CGL context (`fn_100f7a990`), and notifies exit (`ctx+0xED0/+0xF10`).

### 1.2 `FramePacket` & `ImmediateRenderContext` Queue Offsets

| Struct | Offset | Type | Purpose |
|---|---|---|---|
| `ImmediateRenderContext` | `+0x23` | `bool` | Deferred rendering enabled flag (`1` = queued, `0` = immediate) |
| `ImmediateRenderContext` | `+0xA8` | `uint64_t` | Render thread OS TID (`pthread_threadid_np`) |
| `ImmediateRenderContext` | `+0xC0` | `GLuint` | Default Core-profile VAO handle |
| `ImmediateRenderContext` | `+0x730` | `GLuint` | Cached currently bound FBO handle |
| `ImmediateRenderContext` | `+0x734` | `GLuint` | Cached currently bound GLSL program handle |
| `ImmediateRenderContext` | `+0xB4C/+0xB50` | `int32 / GLuint*` | Cached active texture unit index and per-unit bound texture table |
| `ImmediateRenderContext` | `+0xDD8` | `uint8_t` | Render loop running flag (bit 0) |
| `ImmediateRenderContext` | `+0xDD9` | `uint8_t` | Present armed flag (`1` triggers `flushBuffer` after replay) |
| `ImmediateRenderContext` | `+0xF48` | `FrameQueue*` | Double-buffered frame queue (`vtable 0x1011df198`) |
| `ImmediateRenderContext` | `+0xF50` | `FramePacket*` | Currently recording (game-thread) frame packet |
| `ImmediateRenderContext` | `+0xF58` | `FramePacket*` | Currently replaying (render-thread) frame packet |
| `ImmediateRenderContext` | `+0xF60..+0xF70` | `vector<Functor>` | Secondary mutex-protected `0xC0` command/teardown queue (`[begin, end, cap)`) |
| `ImmediateRenderContext` | `+0xF78` | `std::mutex` | Lock guarding secondary queue `[+0xF60, +0xF68)` |
| `ImmediateRenderContext` | `+0xFB8..+0xFC8` | `vector<RetainedRef>` | Deferred release list of `0x18`-byte `{shared_ptr, flags}` records |
| `ImmediateRenderContext` | `+0x1078..+0x1088` | `HashTable` | Pending-destruction tombstone table (checked by resource functors) |
| `ImmediateRenderContext` | `+0x10A0 / +0x10E0` | `std::mutex / bool` | Frame-scoped tombstone mutex and held flag |
| `ImmediateRenderContext` | `+0x10E8..+0x1100` | `vector<uint64> + mutex` | Deferred tombstone-erase queue drained by functor `#53` |
| `ImmediateRenderContext` | `+0x1140` | `RenderState*` | `0x18138`-byte render-state & steady_clock timing block |
| `FramePacket` | `+0x50..+0x60` | `vector<Functor>` | Primary per-frame `0xC0`-stride deferred command vector |
| `FramePacket` | `+0x68..+0x78` | `vector<ScratchRec>` | `0x18`-byte per-frame transient staging allocations (`{size, ptr, is_heap}`) |
| `FramePacket` | `+0x80` | `GLsync` | Cross-context fence awaited before command replay |
| `FramePacket` | `+0x88 / +0xA8` | `PoolVec` | Per-frame `0xC0`-stride and `0x6E0`-stride draw-descriptor pools reset in `fn_100f7ebd0` |
| `FramePacket` | `+0x108..+0x118` | `vector<RetainedRef>` | Frame-retained `shared_ptr` resource handles keeping GPU objects alive until replay |
| `FramePacket` | `+0x128..+0x138` | `HashSet` | Per-frame live-object retention hash set (paired with tombstone table) |

### 1.3 `EnqueueCommand` (`fn_100f7e5f0`) Routing & Tombstone Safety Protocol

`fn_100f7e5f0(ImmediateRenderContext *ctx, DeferredRenderFunctor *cmd)` implements a 3-way dispatch:
1. **Immediate / Same-Thread Fast Path**: If `ctx->deferred == 0` OR `current_tid == ctx->render_tid` (`ctx+0xA8`), invokes `cmd->invoke(&cmd->payload, ctx)` immediately without queuing.
2. **Game-Thread Lock-Free Active Frame Path**: If `current_tid == main_game_tid` (global at `0x102779b98`) AND `ctx->recording_frame != NULL` (`ctx+0xF50`), appends `cmd` directly into `[frame+0x50, frame+0x58)` (inlining `0xC0`-stride growth if `end == cap`).
3. **Off-Thread / Inter-Frame Secondary Queue Path**: Otherwise (worker threads, background asset loaders, or calls outside BeginFrame/EndFrame), locks `ctx+0xF78`, appends `cmd` into `[ctx+0xF60, ctx+0xF68)` (calling `fn_100fa1a20` on growth), and unlocks. `BeginFrame` (`fn_100f7ebd0`) splices this secondary queue into the next frame's command vector; shutdown (`fn_100fa0f20`) drains any remaining teardown functors directly.

**Tombstone Validity Guard**: Most resource-mutating functors (uniform sets, FBO binds, texture sub-uploads, buffer flushes) check whether their target object address is present in `ctx+0x1078` (the pending-destruction tombstone table) while replaying a frame. If tombstoned, the functor verifies membership in the current frame's retention set (`frame+0x128`) and silently returns without issuing GL calls if the resource was already retired before this frame. Functor `#53` (`0x100fa1d40`) decrements tombstone TTL counters at end-of-frame and frees expired entries.

### 1.4 Clean-Room C11 `DeferredRenderFunctor` ABI (`0xC0` / 192 Bytes)

Every command record occupies exactly 192 bytes (`0xC0`), 16-byte aligned, with 160 bytes of inline type-erased small-buffer storage (`+0x10..+0xAF`):

```c
#include <stdalign.h>
#include <stddef.h>
#include <stdint.h>

/* =========================================================================
 * 1. Deferred Render 0xC0-byte (192 B) Command Functor ABI
 * ========================================================================= */
typedef struct rt7_immediate_render_context rt7_immediate_render_context_t;

typedef void (*rt7_functor_invoke_fn)(void *payload, rt7_immediate_render_context_t *ctx);
typedef void (*rt7_functor_move_fn)(void *src_payload, void *dst_payload);
typedef void (*rt7_functor_destroy_fn)(void *payload);

typedef struct rt7_deferred_render_functor {
    alignas(16) rt7_functor_invoke_fn invoke;         /* +0x00 (8 B): NULL = empty / moved-from */
    uint64_t                          _pad08;         /* +0x08 (8 B): aligns payload to 16 B */
    uint8_t                           payload[160];   /* +0x10..+0xAF (160 B): inline lambda capture */
    rt7_functor_move_fn               move_construct; /* +0xB0 (8 B): payload relocation callback */
    rt7_functor_destroy_fn            destroy;        /* +0xB8 (8 B): payload destructor callback */
} rt7_deferred_render_functor_t;

_Static_assert(sizeof(rt7_deferred_render_functor_t) == 0xC0, "functor size must be 192 B");
_Static_assert(alignof(rt7_deferred_render_functor_t) == 16,  "functor align must be 16 B");
_Static_assert(offsetof(rt7_deferred_render_functor_t, invoke)         == 0x00, "invoke offset");
_Static_assert(offsetof(rt7_deferred_render_functor_t, payload)        == 0x10, "payload offset");
_Static_assert(offsetof(rt7_deferred_render_functor_t, move_construct) == 0xB0, "move offset");
_Static_assert(offsetof(rt7_deferred_render_functor_t, destroy)        == 0xB8, "destroy offset");
```

### 1.5 Secondary `0xC0` & Frame-Queue Vector Helpers (`hal_c0_vec_*`)

| VA | Size | Stride | Role | Behavior |
|---|---|---|---|---|
| `0x100fa1a20` | `0x1f0` | `192 B` | `DeferredFunctorVector::GrowAndPush` | Doubles 0xC0-stride functor vector capacity (16-byte aligned alloc), move-constructs existing payloads via +0xB0, emplaces new functor, destroys old elements via +0xB8, frees old buffer. |
| `0x100f7e360` | `0x290` | `24 B` | `FramePacket::AllocateScratch` | Allocates per-frame transient CPU staging memory from frame linear allocator (vtable+0x10) with heap fallback; tracks {size, ptr, is_heap} records in [frame+0x68, frame+0x70). |
| `0x100f7ebd0` | `0x1160` | `192 B` | `ImmediateRenderContext::BeginFrameAndDrainSecondaryQueue` | Acquires recycled frame packet (queue->vtable[5]), destroys prior frame's 0xC0 functors and 0xC0/0x6E0 descriptor pools, enqueues functors #51/#52/#53, splices secondary queue [ctx+0xf60, ctx+0xf68) into [frame+0x50, frame+0x58), and clears backbuffer via fn_100f80010. |
| `0x100f80010` | `0xc40` | `192 B` | `ImmediateRenderContext::ClearRenderTarget` | Thread-aware clear: directly emplaces 0xC0 ClearRenderTarget functor into active frame or secondary queue off render thread; executes glBindFramebuffer/glClearDepth(f)/glClearStencil/glClear on render thread. |
| `0x100fa4530` | `0x1c0` | `24 B` | `RetainedResourceVector::GrowAndPush` | Grows 0x18-byte stride vector of {shared_ptr<Resource>, uint32_t} retained by frames (frame+0x108 / ctx+0xfb8) to guarantee resource lifetime until GPU replay completes. |
| `0x100f9ce60` | `0x7C0` | `56 B (0x38)` | `BufferObjectVector::GrowAndPush` | Observed in `m4_render.txt`: reallocates `0x38`-byte GL buffer tracking records, atomically increments global generation counter, and unmaps (`glBindBuffer(GL_ELEMENT_ARRAY_BUFFER=0x8893)` + `glUnmapBuffer`) + deletes (`glDeleteBuffers`) superseded buffer handles. |

**Important Discovery — Inline-Emplaced Clear Functors Bypassing `fn_100f7e5f0`**: `fn_100f80010` (`ClearRenderTarget`) directly emplaces `0xC0`-byte functors into `[frame+0x50, frame+0x58)` or `[ctx+0xF60, ctx+0xF68)` without calling `fn_100f7e5f0`, introducing two additional functor triples:

| Variant | Invoke VA | Move VA | Destroy VA | Target Queue | Metal Equivalent |
|---|---|---|---|---|---|
| `ClearRenderTarget_FrameQueue` | `0x100fa2d60` | `0x100fa2cc0` | `0x100fa2e10` | `active_frame [frame+0x50, frame+0x58)` | MTLRenderPassDescriptor loadAction = MTLLoadActionClear with clearColor / clearDepth / clearStencil. |
| `ClearRenderTarget_SecondaryQueue` | `0x100fa2ec0` | `0x100fa2e20` | `0x100fa2f70` | `secondary_mutex_queue [ctx+0xf60, ctx+0xf68)` | Deferred MTLRenderPassDescriptor clear recorded into off-frame command queue. |

---

## 2. Complete Catalog of All 53 Deferred Render Functor Triples (183 Enqueue Sites)

Across the entire `osclient` binary, `fn_100f7e5f0` is invoked from **183 call sites** across **90 unique caller functions**: **182 sites** statically construct one of **53 distinct `(invoke, move, destroy)` functor triples**, and **1 site** (`0x100f818be` inside `0x100f80c50`) forwards a pre-constructed `DeferredRenderFunctor*` without local triple `LEA`s (`182 + 1 = 183`).

### 2.1 Category Summary

| HAL Subsystem Category | Distinct Functors | Resolved Enqueue Sites | Primary Role |
|---|---:|---:|---|
| **Buffer/Texture Upload** | 8 | 8 | Texture sub-image/atlas uploads, mipmap gen, PBO/VBO streaming, mapped flush, async GPU->CPU readback |
| **Context/Sync** | 6 | 6 | End-of-frame present arming, `GLsync` waits, `glFlush`, spinlock/atomic handoff, tombstone GC |
| **Draw/UI 2D** | 3 | 3 | 2D UI composite passes, sprite/atlas draws, double-buffered UI VBO batching |
| **FBO/RenderTarget** | 10 | 35 | FBO lifecycle, color/depth/cubemap/layer attachment binding, `glDrawBuffers` |
| **Query/Profiling** | 6 | 7 | GPU timer/occlusion query lifecycle (`glGenQueries`/`glBeginQuery`/`glQueryCounter`/`glEndQuery`/`glDeleteQueries`) & frame stats |
| **Resource Teardown** | 5 | 9 | Deferred `glDeleteTextures`, `glDeleteRenderbuffers`, VAO cache purges, UBO TTL sweeps |
| **Shader/Uniform** | 14 | 113 | Legacy non-UBO fallback & UI uniform setters (`glUseProgram` + `glUniform*`) |
| **State/Pipeline** | 1 | 1 | UI depth/stencil state preset switching |
| **Forwarded / Indirect (`0x100f818be`)** | — | 1 | Pre-built functor pointer forwarded to `fn_100f7e5f0` inside `0x100f80c50` |
| **Total** | **53** | **183** | Complete coverage of all 183 `fn_100f7e5f0` sites |

### 2.2 Context/Sync (6 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #18 | `0x100980f60` (`0x80`) | `0x100980f40` / `0x100980fe0` | 1 | *(HAL/CPU)* | **payload+0x00: target_obj*; +0x08: ui_state*; +0x10: render_state*; +0x18: frame_ptr; +0x20: atomic_int* spinlock; +0x28: uint8_t flag** — Deferred UI/render-thread spinlock handoff: acquires atomic spinlock (*payload[4], backing off with usleep(10ms) every 100k spins) and publishes synced frame/state pointers across UI and render state. | Replace spinlock with MTLSharedEvent / lock-free triple-buffered frame-state ring. |
| #21 | `0x100981000` (`0x20`) | `0x100980ff0` / `0x100981020` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer*** — Deferred atomic lock/fence release: atomically clears flag at *(payload[0] + 0xF07320) = 0 to signal render-thread consumption complete. | Signal dispatch_semaphore_t or atomic release in MTLCommandBuffer addCompletedHandler. |
| #22 | `0x100c1b3d0` (`0x10`) | `0x100c1b3c0` / `0x100c1b3e0` | 1 | `glFlush` | **payload: empty (void)** — Deferred explicit glFlush() command barrier. | MTLCommandBuffer commit (or no-op if intra-frame). |
| #46 | `0x100f67dd0` (`0x1a0`) | `0x100f67dc0` / `0x100f67f70` | 1 | `glWaitSync`, `glIsSync`, `glDeleteSync`, `glFlush` | **payload+0x00: ShaderProgram*** — Deferred shader/program async-compile GLsync wait: tombstone-checks ShaderProgram, waits on *(prog+0x3B0) via glWaitSync(GL_TIMEOUT_IGNORED) or glFlush fallback, deletes sync handle. | Await MTLLibrary / MTLRenderPipelineState async completion or MTLSharedEvent. |
| #51 | `0x100fa1c20` (`0x20`) | `0x100fa1c10` / `0x100fa1c40` | 1 | *(HAL/CPU)* | **payload+0x00: ImmediateRenderContext_OGL*** — Deferred End-of-Frame Present marker: sets *(ctx+0xDD9) = 1 so render thread calls [NSOpenGLContext flushBuffer], and resets frame state flags *(ctx+0x1148) = 0. | Mark MTLCommandBuffer to call presentDrawable: before commit. |
| #53 | `0x100fa1d40` (`0x350`) | `0x100fa1d30` / `0x100fa2090` | 1 | *(HAL/CPU)* | **payload+0x00: ImmediateRenderContext_OGL*** — Deferred End-of-Frame steady_clock timer & Tombstone GC: records frame timestamps into *(ctx+0x1140)+0x180F8..0x18128, decrements TTLs in tombstone hash table (ctx+0x1078) freeing expired entries, and drains deferred-remove list [ctx+0x10E8, ctx+0x10F0). | Update frame timing telemetry and advance triple-buffered Metal resource retirement queue. |

### 2.3 Draw/UI 2D (3 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #13 | `0x10097b5c0` (`0x1cb0`) | `0x10097b5a0` / `0x10097d270` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer* (captured scene/UI draw-state snapshot)** — Deferred 2D/UI composite pass executor (size 0x1CB0): resolves uInvViewportSize / uOriginShift uniforms, binds UI state/textures, and issues 4 HAL draw calls (fn_100f81ed0 + fn_100f88320). | Encode 2D UI render pass in MTLRenderCommandEncoder with vertex/fragment buffers and drawPrimitives. |
| #14 | `0x10097d2a0` (`0xb70`) | `0x10097d280` / `0x10097de10` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer* (captured UI sprite batch)** — Deferred 2D/UI atlas/sprite quad draw (size 0xB70): binds uUITextureSize, uInvUITextureSize, uInvViewportSize, updates vertex state, and dispatches draw call. | Encode UI sprite/quad draw call with Metal constant buffer + texture atlas. |
| #17 | `0x1009808e0` (`0x60`) | `0x1009808b0` / `0x100980940` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DBatchSystem*; +0x08: bool rebuild_flag; +0x0C..+0x37: viewport/scissor/batch metadata** — Deferred UI vertex stream builder & VBO ring flush: flips double-buffered UI draw lists, harvests retired entries, maps/allocates 2 MiB GL_ARRAY_BUFFER (0x8892) chunks, and packs UI quad/triangle geometry. | Pack UI vertices into shared triple-buffered 2 MiB MTLBuffer on UMA (zero map/unmap overhead). |

### 2.4 State/Pipeline (1 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #19 | `0x100981590` (`0x20`) | `0x100981580` / `0x1009815b0` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer*; +0x08: bool enable_depth_stencil_mode** — Deferred UI depth/stencil state preset toggle: switches cached depth-compare/stencil-op descriptors (0x0201 GL_LESS / 0x0203 GL_LEQUAL / 0x0207 GL_ALWAYS, 0x1E00 GL_KEEP / 0x1E01 GL_REPLACE) on UI renderer. | Select pre-compiled id<MTLDepthStencilState> variant on MTLRenderCommandEncoder. |

### 2.5 Buffer/Texture Upload (8 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #15 | `0x10097de50` (`0x22e0`) | `0x10097de20` / `0x100980130` | 1 | `glBindBuffer`, `glGetIntegerv` | **payload+0x00: UI2DTextureStream*; +0x18: dirty tile/update descriptor** — Deferred 2D/UI PBO/VBO streaming upload (size 0x22E0): allocates/maps GL_PIXEL_UNPACK_BUFFER (0x88EC) & GL_ARRAY_BUFFER (0x8892) ring buffers, updates dirty 32x32 UI tile bitmask, uploads texture/vertex data. | Write directly into MTLResourceStorageModeShared ring MTLBuffer + blit into private MTLTexture via MTLBlitCommandEncoder. |
| #16 | `0x1009804b0` (`0xd0`) | `0x100980170` / `0x100980580` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer*; +0x08..: RB-tree header/root of dirty 128x128 atlas pages** — Deferred UI texture atlas tile upload loop: traverses RB-tree of dirty 128x128 UI atlas pages and uploads each via Texture2D SubImage helper (fn_100f3fc60). | Encode MTLTexture replaceRegion or MTLBlitCommandEncoder copyFromBuffer for each dirty 128x128 tile. |
| #20 | `0x100980690` (`0x40`) | `0x1009805a0` / `0x1009806d0` | 1 | *(HAL/CPU)* | **payload+0x00: UI2DRenderer*; +0x18: const void* pixel_data** — Deferred full-surface UI texture upload: invokes Texture2D upload helper (fn_100f3fc60) over full width x height of UI canvas texture. | MTLBlitCommandEncoder copyFromBuffer -> MTLTexture (or replaceRegion on shared texture). |
| #23 | `0x100f45940` (`0x1f0`) | `0x100f45930` / `0x100f45b30` | 1 | `glActiveTexture`, `glBindTexture`, `glGenerateMipmap` | **payload+0x00: Texture_OGL*** — Deferred texture mipmap chain generation: tombstone-checks texture, binds to TU0 (GL_TEXTURE0), calls glGenerateMipmap(target), restores TU0 state. | MTLBlitCommandEncoder generateMipmapsForTexture:. |
| #25 | `0x100f45c50` (`0x150`) | `0x100f45b40` / `0x100f45da0` | 1 | *(HAL/CPU)* | **payload+0x00: Texture_OGL*; +0x08..+0x27: 8 x int32 (level,x,y,z,w,h,d,face/fmt); +0x30: const void* pixels** — Deferred 2D/3D/Cube texture sub-region upload: tombstone-checks texture, then invokes Texture_OGL::UploadSubImage (fn_100f3f5d0) with level, x/y/z, w/h/d, format, and pixel pointer. | MTLBlitCommandEncoder copyFromBuffer:sourceOffset:sourceBytesPerRow:sourceBytesPerImage:sourceSize:toTexture:destinationSlice:destinationLevel:destinationOrigin:. |
| #34 | `0x100f669e0` (`0x120`) | `0x100f669d0` / `0x100f66b00` | 1 | `glBindBuffer`, `glActiveTexture`, `glBindTexture`, `glGetTexImage`, `glGetProgramResourceIndex`, `glWaitSync`, `glIsSync`, `glDeleteSync`, `glFenceSync`, `glFlush` | **payload+0x00: AsyncReadbackRequest*; +0x08: int32_t slot_index** — Deferred GPU->CPU texture readback: binds GL_PIXEL_PACK_BUFFER (0x88EB) + glGetTexImage, OR dispatches compute/shader SSBO ('uStorageBuffer', GL_SHADER_STORAGE_BLOCK=0x92E6) readback pass, then inserts GLsync fence (glFenceSync GL_SYNC_GPU_COMMANDS_COMPLETE=0x9117) + glFlush. | MTLBlitCommandEncoder copyFromTexture:toBuffer: (shared MTLBuffer) + MTLCommandBuffer addCompletedHandler / MTLSharedEvent. |
| #48 | `0x100f9f490` (`0x140`) | `0x100f9f470` / `0x100f9f5d0` | 1 | `glFlushMappedBufferRange` | **payload+0x00: Buffer_OGL*; +0x08: GLenum buffer_target** — Deferred explicit mapped buffer range flush: tombstone-checks Buffer_OGL, binds buffer target (fn_100f77c30), calls glFlushMappedBufferRange(target, offset, length). | No-op on Apple Silicon UMA MTLResourceStorageModeShared (coherent); didModifyRange: only on discrete macOS Managed buffers. |
| #49 | `0x100f9f850` (`0x140`) | `0x100f9f750` / `0x100f9f990` | 1 | *(HAL/CPU)* | **payload+0x00: Buffer_OGL*; +0x08: const char* label; +0x10: GLenum target; +0x14: GLenum usage; +0x18: uint32_t offset; +0x1C: uint32_t size; +0x28: const void* data; +0x50: bool flag** — Deferred buffer sub-data upload: tombstone-checks Buffer_OGL, then calls Buffer_OGL::UploadSubData (fn_100f78260) with target, usage, offset, size, data ptr, and orphan/discard flag. | memcpy into ring-buffered MTLResourceStorageModeShared MTLBuffer (or MTLBlitCommandEncoder for private buffers). |

### 2.6 Shader/Uniform (14 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #1 | `0x100f6af40` (`0x190`) | `0x100f6af30` / `0x100f6b0d0` | 69 | `glUseProgram`, `glUniform1f` | **payload+0x00: ShaderProgram*; +0x08: float value; +0x0C: GLint location** — Deferred glUniform1f update (scalar float) with tombstone validity check, async shader-ready wait, and cached program bind. | Update inline uniform/constant buffer slot (float) in MTLRenderCommandEncoder setVertexBytes/setFragmentBytes or ring UBO. |
| #2 | `0x100f6a640` (`0x1a0`) | `0x100f6a620` / `0x100f6a7e0` | 18 | `glUseProgram`, `glUniform3fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C..+0x17: float[3] inline vec3** — Deferred glUniform3fv update (single vec3, count=1) with tombstone check and cached program bind. | Write 12B/16B float3 uniform into Metal constant ring buffer. |
| #5 | `0x100f6ad80` (`0x1a0`) | `0x100f6ad60` / `0x100f6af20` | 8 | `glUseProgram`, `glUniform2f` | **payload+0x00: ShaderProgram*; +0x08: float y (or v1); +0x0C: GLint location; +0x10: float x (or v0)** — Deferred glUniform2f update (two scalar floats) with tombstone check and cached program bind. | Write float2 uniform into Metal constant ring buffer. |
| #6 | `0x100f6b470` (`0x190`) | `0x100f6b460` / `0x100f6b600` | 8 | `glUseProgram`, `glUniform1i` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLint value** — Deferred glUniform1i update (scalar int / sampler index) with tombstone check and cached program bind. | Write int32 uniform or bind texture slot in Metal argument table / constant buffer. |
| #37 | `0x100f69d30` (`0x1a0`) | `0x100f69d10` / `0x100f69ed0` | 1 | `glUseProgram`, `glUniformMatrix4fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const float* data** — Deferred glUniformMatrix4fv array update (transpose=GL_FALSE) with tombstone check and cached program bind. | Copy count * 64 B float4x4 array into Metal constant buffer. |
| #38 | `0x100f69f00` (`0x1a0`) | `0x100f69ee0` / `0x100f6a0a0` | 1 | `glUseProgram`, `glUniformMatrix2fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const float* data** — Deferred glUniformMatrix2fv array update (transpose=GL_FALSE) with tombstone check and cached program bind. | Copy count * float2x2 (padded to std140/MSL alignment) into Metal constant buffer. |
| #39 | `0x100f6a0d0` (`0x1a0`) | `0x100f6a0b0` / `0x100f6a270` | 1 | `glUseProgram`, `glUniform4fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const float* data** — Deferred glUniform4fv array update (overload A, caller 0x100f5d540) with tombstone check and cached program bind. | Copy count * 16 B float4 array into Metal constant buffer. |
| #40 | `0x100f6a2a0` (`0x1a0`) | `0x100f6a280` / `0x100f6a440` | 1 | `glUseProgram`, `glUniform2uiv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const uint32_t* data** — Deferred glUniform2uiv array update with tombstone check and cached program bind. | Copy count * uint2 array (std140 16B stride if UBO) into Metal constant buffer. |
| #41 | `0x100f6a470` (`0x1a0`) | `0x100f6a450` / `0x100f6a610` | 1 | `glUseProgram`, `glUniform4fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x10..+0x1F: float[4] inline vec4** — Deferred glUniform4fv single-vector inline update (count=1, inline vec4 at payload+0x10) with tombstone check and cached program bind. | Write 16 B float4 into Metal constant buffer. |
| #42 | `0x100f6a810` (`0x1a0`) | `0x100f6a7f0` / `0x100f6a9b0` | 1 | `glUseProgram`, `glUniform4fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const float* data** — Deferred glUniform4fv array update (overload B, caller 0x100f5dad0) with tombstone check and cached program bind. | Copy count * 16 B float4 array into Metal constant buffer. |
| #43 | `0x100f6a9e0` (`0x1a0`) | `0x100f6a9c0` / `0x100f6ab80` | 1 | `glUseProgram`, `glUniform2fv` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLsizei count; +0x18: const float* data** — Deferred glUniform2fv array update with tombstone check and cached program bind. | Copy count * 8 B float2 array into Metal constant buffer. |
| #44 | `0x100f6abb0` (`0x1a0`) | `0x100f6ab90` / `0x100f6ad50` | 1 | `glUseProgram`, `glUniform4f` | **payload+0x00: ShaderProgram*; +0x08: float w; +0x0C: GLint location; +0x10: float x; +0x14: float y; +0x18: float z** — Deferred glUniform4f scalar-component update (4 inline floats) with tombstone check and cached program bind. | Write 16 B float4 into Metal constant buffer. |
| #45 | `0x100f6b100` (`0x1a0`) | `0x100f6b0e0` / `0x100f6b2a0` | 1 | `glUseProgram`, `glUniform4i` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: int x; +0x10: int y; +0x14: int z; +0x18: int w** — Deferred glUniform4i scalar-component update (4 inline int32s) with tombstone check and cached program bind. | Write 16 B int4 into Metal constant buffer. |
| #47 | `0x100f6b2c0` (`0x190`) | `0x100f6b2b0` / `0x100f6b450` | 1 | `glUseProgram`, `glUniform1i` | **payload+0x00: ShaderProgram*; +0x08: GLint location; +0x0C: GLint texture_unit** — Deferred glUniform1i sampler-unit binding update (caller 0x100f62dd0) with tombstone check and cached program bind. | Bind texture slot index in Metal fragment/vertex texture table. |

### 2.7 FBO/RenderTarget (10 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #3 | `0x100f66ed0` (`0xe0`) | `0x100f66ec0` / `0x100f66fb0` | 12 | `glBindFramebuffer`, `glFramebufferTexture2D` | **payload+0x00: RenderTarget*; +0x08: uint32_t color_slot; +0x0C: uint16_t gl_cube_face_target** — Deferred cubemap-face color attachment rebind on an existing FBO (binds GL_TEXTURE_CUBE_MAP_POSITIVE_X..NEGATIVE_Z target to color slot). | Configure MTLRenderPassDescriptor colorAttachments[slot].slice = cubeFace for next render pass. |
| #4 | `0x100f67430` (`0x230`) | `0x100f67420` / `0x100f67660` | 11 | `glBindFramebuffer`, `glFramebufferRenderbuffer`, `glFramebufferTexture2D`, `glCheckFramebufferStatus` | **payload+0x00: RenderTarget*; +0x08: TextureOrRBO* depth_surface** — Deferred FBO depth (and stencil if format==0x0B D24S8) attachment bind with tombstone check and completeness check. | Configure MTLRenderPassDescriptor depthAttachment (+ stencilAttachment for Depth24Stencil8/Depth32FloatStencil8). |
| #7 | `0x100f67680` (`0x450`) | `0x100f67670` / `0x100f67ad0` | 4 | `glBindFramebuffer`, `glFramebufferTexture2D`, `glFramebufferTexture3D` | **payload+0x00: RenderTarget*** — Deferred detach of all color attachments (2D/3D/Cube/Array/MS) and depth/stencil attachments from FBO, releasing owned refs. | Clear MTLRenderPassDescriptor attachment references and release strong texture refs. |
| #9 | `0x100f66fe0` (`0xc0`) | `0x100f66fc0` / `0x100f670a0` | 2 | `glBindFramebuffer`, `glFramebufferTexture2D`, `glFramebufferTexture3D`, `glFramebufferTextureLayer`, `glFramebufferRenderbuffer` | **payload+0x00: RenderTarget*; +0x08: uint32_t color_slot; +0x0C: uint32_t mip_level; +0x10: uint32_t layer_slice** — Deferred rebind of a single FBO color attachment at a specific mip level and/or array/3D slice. | Set MTLRenderPassDescriptor colorAttachments[slot].level = mip, .slice/.depthPlane = layer. |
| #30 | `0x100f66bd0` (`0x10`) | `0x100f66bc0` / `0x100f66be0` | 1 | `glGenFramebuffers`, `glBindFramebuffer`, `glFramebufferTexture2D`, `glFramebufferRenderbuffer`, `glDrawBuffers`, `glDrawBuffer`, `glReadBuffer`, `glCheckFramebufferStatus` | **payload+0x00: RenderTarget_OGL*** — Deferred FBO creation (initial RT creation site 0x100f47060): tail-calls RenderTarget_OGL::CreateFramebuffer (glGenFramebuffers, attaches color MRTs + depth/stencil, configures glDrawBuffers, asserts GL_FRAMEBUFFER_COMPLETE=0x8CD5). | Validate and construct immutable MTLRenderPassDescriptor template from attachment textures. |
| #32 | `0x100f666b0` (`0x10`) | `0x100f666a0` / `0x100f666c0` | 1 | `glIsFramebuffer`, `glDeleteFramebuffers` | **payload+0x00: RenderTarget_OGL*** — Deferred FBO deletion: if currently bound, rebinds backbuffer FBO, atomically clears FBO handle, calls glDeleteFramebuffers(1, &id), releases attachment refs. | Release MTLRenderPassDescriptor / attachment strong references. |
| #33 | `0x100f67140` (`0x2d0`) | `0x100f670b0` / `0x100f67410` | 1 | `glBindFramebuffer`, `glCheckFramebufferStatus` | **payload+0x00: RenderTarget_OGL*; +0x08: int mip; +0x0C: int layer; +0x10: uint16_t cube_face; +0x18..+0x28: vector<Texture*>** — Deferred FBO color-attachment vector update: copies new color attachment pointer list into RenderTarget, tombstone-checks every texture, binds FBO, attaches each color target (via fn_100f59830) with mip/layer/face, and validates completeness. | Update MTLRenderPassDescriptor colorAttachments array for subsequent render passes. |
| #35 | `0x100f66b60` (`0x10`) | `0x100f66b50` / `0x100f66b70` | 1 | `glGenFramebuffers`, `glBindFramebuffer`, `glFramebufferTexture2D`, `glFramebufferRenderbuffer`, `glDrawBuffers`, `glDrawBuffer`, `glReadBuffer`, `glCheckFramebufferStatus` | **payload+0x00: RenderTarget_OGL*** — Deferred FBO recreation (RT rebuild site 0x100f59990): second C++ lambda thunk tail-calling RenderTarget_OGL::CreateFramebuffer. | Rebuild MTLRenderPassDescriptor after resize / attachment change. |
| #36 | `0x100f66c70` (`0x1e0`) | `0x100f66bf0` / `0x100f66e50` | 1 | `glBindFramebuffer`, `glDrawBuffers` | **payload+0x00: RenderTarget_OGL*; +0x08: begin_ptr; +0x10: end_ptr (pair<uint32_t slot, ...> array)** — Deferred FBO MRT draw-buffer mask update: deduplicates attachment indices into GL_COLOR_ATTACHMENT0 (0x8CE0)+i array, calls glDrawBuffers, restores prior FBO binding, and updates RenderTarget's active draw-buffer vector. | Configure MTLRenderPipelineDescriptor colorAttachments pixelFormats / writeMasks and MTLRenderPassDescriptor. |
| #50 | `0x100f67af0` (`0x1c0`) | `0x100f67ae0` / `0x100f67cb0` | 1 | `glBindFramebuffer`, `glFramebufferTexture2D` | **payload+0x00: RenderTarget_OGL*** — Deferred FBO depth/stencil attachment detach: binds FBO, calls glFramebufferTexture2D(..., 0, 0) for GL_DEPTH_ATTACHMENT (0x8D00) & GL_STENCIL_ATTACHMENT (0x8D20), clears and releases depth ref. | Clear MTLRenderPassDescriptor depthAttachment/stencilAttachment texture pointers. |

### 2.8 Query/Profiling (6 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #10 | `0x100f46510` (`0x100`) | `0x100f46500` / `0x100f46610` | 2 | *(HAL/CPU)* | **payload+0x00: GpuQueryObject*** — Deferred GPU timer/occlusion query teardown relay: detaches query object and schedules secondary cleanup functor (0x100f46450) via fn_100f7dc70. | Release MTLCounterSampleBuffer / visibility result buffer slice on command buffer completion. |
| #26 | `0x100f46350` (`0x80`) | `0x100f46340` / `0x100f463d0` | 1 | `glBeginQuery`, `glQueryCounter` | **payload+0x00: GpuQueryObject*** — Deferred GPU query begin / timestamp capture: advances ring cursor under query mutex; emits glQueryCounter(GL_TIMESTAMP=0x8E28) for timestamps or glBeginQuery for occlusion/elapsed queries. | MTLCommandEncoder sampleCountersInBuffer:atSampleIndex: or setVisibilityResultMode:offset:. |
| #27 | `0x100f463f0` (`0x40`) | `0x100f463e0` / `0x100f46430` | 1 | `glEndQuery` | **payload+0x00: GpuQueryObject*** — Deferred GPU query end: emits glEndQuery(target) for non-timestamp queries, marks pending-result flag, and unlocks query mutex. | End visibility result range or record end counter sample in MTLCounterSampleBuffer. |
| #28 | `0x100f46320` (`0x10`) | `0x100f46310` / `0x100f46330` | 1 | `glDeleteQueries` | **payload+0x00: GpuQueryObject*** — Deferred GPU query object deletion: locks query mutex, calls glDeleteQueries(count, ids) on render thread, zeroes ID array, marks state=4 (deleted). | Release MTLCounterSampleBuffer / visibility result buffer allocation. |
| #29 | `0x100f46280` (`0x80`) | `0x100f46260` / `0x100f46300` | 1 | `glGenQueries` | **payload+0x00: GpuQueryObject*; +0x08: uint64_t initial_state** — Deferred GPU query object allocation: locks query mutex, calls glGenQueries(count, ids), updates query state. | Allocate slot range in MTLCounterSampleBuffer / MTLBuffer visibility heap. |
| #52 | `0x100fa1c60` (`0xc0`) | `0x100fa1c50` / `0x100fa1d20` | 1 | *(HAL/CPU)* | **payload+0x00: ImmediateRenderContext_OGL*** — Deferred per-frame draw/state counter rollup: averages draw/batch/primitive counters over N frames (*(ctx+0x40)), publishes snapshot fields, resets per-frame accumulators, and updates perf monitor (fn_100f7a510). | Update host-side Metal frame telemetry counters. |

### 2.9 Resource Teardown (5 Functors)

| ID | Invoke VA (Size) | Move / Destroy VAs | Sites | GL Calls | Payload & HAL Operation | Metal / MoltenVK Equivalent |
|---:|---|---|---:|---|---|---|
| #8 | `0x100f45190` (`0x130`) | `0x100f45180` / `0x100f454b0` | 3 | *(HAL/CPU)* | **payload+0x00: BufferOrVAOCacheManager*** — Deferred VAO cache purge: iterates locked VAO-cache RB-tree on resource manager and invokes vtable teardown on every cached VAO entry. | No-op / clear cached MTLVertexDescriptor pipeline lookup table (Metal has no mutable VAO objects). |
| #11 | `0x100f45860` (`0xc0`) | `0x100f45850` / `0x100f45920` | 2 | `glIsTexture`, `glDeleteTextures`, `glActiveTexture`, `glBindTexture` | **payload+0x00: GLuint texture_id** — Deferred OpenGL texture deletion (glDeleteTextures) plus invalidation of any cached texture unit binding referencing the deleted handle. | Release id<MTLTexture> ARC/strong reference after GPU command buffer completion handler. |
| #12 | `0x100f45800` (`0x40`) | `0x100f457f0` / `0x100f45840` | 2 | `glIsRenderbuffer`, `glDeleteRenderbuffers` | **payload+0x00: GLuint renderbuffer_id** — Deferred OpenGL renderbuffer deletion (glIsRenderbuffer + glDeleteRenderbuffers). | Release memoryless/private id<MTLTexture> backing the renderbuffer. |
| #24 | `0x100f454d0` (`0x310`) | `0x100f454c0` / `0x100f457e0` | 1 | *(HAL/CPU)* | **payload+0x00: BufferVAOCacheManager*** — Deferred VAO & buffer deletion batch drain: flushes pending-delete buffer/VAO lists ([mgr+0xF81A0..0xF8208]) under mutex, pruning stale VAO cache entries referencing deleted buffers. | No-op for VAO pruning; release pending id<MTLBuffer> refs via frame completion pool. |
| #31 | `0x100f66670` (`0x20`) | `0x100f66660` / `0x100f66690` | 1 | *(HAL/CPU)* | **payload+0x00: UboPoolManager*** — Deferred UBO cache TTL sweep: marks active UBO entry TTL=6, decrements TTL counters across UBO hash cache (*(ctx+0x9420)), and evicts/destroys expired UBO buffers. | Advance ring-buffer frame epoch and recycle unused MTLBuffer sub-allocations. |

---

## 3. Complete `std140` Uniform Buffer Object (UBO) Catalog (25 Full + 6 Bonus)

### 3.1 Naming, Hashing & Two-Tier Binding Slot Architecture

- **Cross-Backend Block Macro**: `ShaderUtils.cpp` (`0x100f60650`) defines `UNIFORM_BUFFER_BEGIN(name)` as `layout(std140) uniform name {` on OpenGL (and strips it on legacy non-UBO paths, where individual uniform functors `#1/#2/#5/#6/#37..#45/#47` serve as fallback).
- **Block & Uniform Name Hashing (`FNV-1 32-bit`)**: Every UBO lookup in `fn_100f62bd0` and uniform lookup in `fn_100f5cfa0` passes a `{const char *name, uint32_t hash}` pair initialized under a one-time `__cxa_guard` static. **Verified 34/34 exact match** against standard **32-bit FNV-1** (multiply-then-XOR — *not* FNV-1a): `h = 0x811C9DC5; for (b : name) h = (h * 0x01000193u) ^ (uint8_t)b;`.
- **Two-Tier Binding Slot Allocation**:
  - **Global Scene Subsystems (Slots `0..17`)**: Dynamically assigned per-subsystem binding indices stored on each subsystem instance (e.g., `PointLightIndices` verified at slot `5`, `ViewTransforms` at `subsystem+0x1E8`, `Sunlight` at `subsystem+0x130`, `SunlightShadows` at `subsystem+0x310`).
  - **Fixed Pass-Local Slots (Slots `18..23` / `0x12..0x17`)**: Hardcoded per shader family via `glUniformBlockBinding`:
    - **Models (`fn_100c51040`)**: `18 = ModelConsts`, `19 = BatchConsts`, `20 = VertexTransformData`, `21 = VolumetricScatteringConsts`, `5 = PointLightIndices`.
    - **Terrain (`fn_100bea2f0`)**: `18 = TerrainConsts`, `5 = PointLightIndices`.
    - **Billboards (`fn_100c41a10`)**: `18 = VertexTransformData`, `19 = BilloardConsts`, `20 = VolumetricScatteringConsts`.
    - **Particles (`fn_100c292b0`)**: `18 = VolumetricScatteringConsts`, `19 = ParticleConsts`.
    - **Water (`fn_100bf1560`)**: `22 = VolumetricScatteringConsts`, `23 = WaterShaderConsts`.
    - **SkyBox (`fn_100cd7ef0`)**: `18 = SkyBoxConsts`.
    - **Volumetric Post-Passes (`fn_100cf7d70`)**: `18 = ViewTransforms`, `19 = VolumetricScatteringConsts` (or `TemporalReprojectionConsts` in reprojection pass); `0 = BilateralBlur` (standalone pass).
- **Runtime Validation**: Every binder immediately queries `glGetActiveUniformBlockiv(prog, blockIdx, GL_UNIFORM_BLOCK_DATA_SIZE = 0x8A40, &size)` after `glUniformBlockBinding`.

### 3.2 Shared `std140` Helper Structs

#### `NormalMapTexCoordParams` (cstring `0x1010f3ce2`, `std140` size = **96 B**, align = 16 B)
Water normal map UV flow/scale/rotation descriptor (2 x mat2 columns each padded to 16B in std140).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) |
|---:|---|---|---|---|---:|---:|
| 0 | `0x00` | `flowSpeed_spareyzw` | `vec4` | `float[4]` | 16 | 16 |
| 16 | `0x10` | `uvScale_uvOffset` | `vec4` | `float[4]` | 16 | 16 |
| 32 | `0x20` | `uvRotation` | `mat2` | `float[2][4]` | 32 | 16 |
| 64 | `0x40` | `flowRotation` | `mat2` | `float[2][4]` | 32 | 16 |

#### `CubeMapFaceUVExtents` (cstring `0x1010f4ee1`, `std140` size = **96 B**, align = 16 B)
Atlas UV extents for each of the 6 cubemap faces of a point-light shadow map.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) |
|---:|---|---|---|---|---:|---:|
| 0 | `0x00` | `FaceUVExtentsPosX` | `vec4` | `float[4]` | 16 | 16 |
| 16 | `0x10` | `FaceUVExtentsNegX` | `vec4` | `float[4]` | 16 | 16 |
| 32 | `0x20` | `FaceUVExtentsPosY` | `vec4` | `float[4]` | 16 | 16 |
| 48 | `0x30` | `FaceUVExtentsNegY` | `vec4` | `float[4]` | 16 | 16 |
| 64 | `0x40` | `FaceUVExtentsPosZ` | `vec4` | `float[4]` | 16 | 16 |
| 80 | `0x50` | `FaceUVExtentsNegZ` | `vec4` | `float[4]` | 16 | 16 |

#### `PointLightSMConsts` (cstring `0x1010f4fd0`, `std140` size = **144 B**, align = 16 B)
Per-point-light shadow map configuration including 6-face atlas extents.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) |
|---:|---|---|---|---|---:|---:|
| 0 | `0x00` | `EnabledFadeViewParams` | `vec4` | `float[4]` | 16 | 16 |
| 16 | `0x10` | `FilterBiasParams` | `vec4` | `float[4]` | 16 | 16 |
| 32 | `0x20` | `AtlasFaceUVScale` | `vec2` | `float[2]` | 8 | 8 |
| 40 | `0x28` | `AtlasFaceUVTexelSize` | `vec2` | `float[2]` | 8 | 8 |
| 48 | `0x30` | `AtlasFaceUVExtents` | `CubeMapFaceUVExtents` | `rt7_CubeMapFaceUVExtents_t` | 96 | 16 |

### 3.3 Core 5 UBOs — Clean-Room C11 `alignas(16)` Struct Definitions

All five core structs below have been compiler-verified with `clang -std=c11 -Wall -Wextra` using `_Static_assert` on both `sizeof` and key `offsetof` landmarks, and cross-checked against our OpenGL 4.5 Section 7.6.2.2 `std140` calculator (plus binary upload sizes where observed, e.g., `ViewTransforms == 400 B` at `fn_100cf7d70`):

```c
/* Core 5 RuneTek 7 std140 UBOs (requires <stdalign.h>, <stddef.h>, <stdint.h>) */
typedef float rt7_vec4_t[4];
typedef float rt7_mat4_t[16]; /* column-major 4x4 (4 x vec4 columns) */

/* 2.1 ViewTransforms (FNV-1 0x376f8fc1, 400 B / 0x190, slot dynamic+0x1e8 or 18) */
typedef struct rt7_ubo_view_transforms {
    alignas(16) float uCameraPosition[3]; /* +0x000 (12 B, align 16) */
    float             _pad_00c;           /* +0x00C ( 4 B, implicit std140 gap before mat4) */
    rt7_mat4_t        uViewMatrix;        /* +0x010 (64 B, align 16) */
    rt7_mat4_t        uInvViewMatrix;     /* +0x050 (64 B, align 16) */
    rt7_mat4_t        uProjectionMatrix;  /* +0x090 (64 B, align 16) */
    rt7_mat4_t        uViewProjMatrix;    /* +0x0D0 (64 B, align 16) */
    rt7_mat4_t        uInvViewProjMatrix; /* +0x110 (64 B, align 16) */
    rt7_vec4_t        uZBufferParams;         /* +0x150 (16 B, align 16) */
    rt7_vec4_t        uViewportLookupScale;   /* +0x160 (16 B, align 16) */
    rt7_vec4_t        uViewportOffsetScale;   /* +0x170 (16 B, align 16) */
    rt7_vec4_t        uFullScreenLookupScale; /* +0x180 (16 B, align 16) */
} rt7_ubo_view_transforms_t;

_Static_assert(sizeof(rt7_ubo_view_transforms_t) == 400, "ViewTransforms must be 400 B");
_Static_assert(alignof(rt7_ubo_view_transforms_t) == 16, "ViewTransforms align 16");
_Static_assert(offsetof(rt7_ubo_view_transforms_t, uViewMatrix)            == 0x010, "uViewMatrix");
_Static_assert(offsetof(rt7_ubo_view_transforms_t, uInvViewProjMatrix)     == 0x110, "uInvViewProjMatrix");
_Static_assert(offsetof(rt7_ubo_view_transforms_t, uZBufferParams)         == 0x150, "uZBufferParams");
_Static_assert(offsetof(rt7_ubo_view_transforms_t, uFullScreenLookupScale) == 0x180, "uFullScreenLookupScale");

/* 2.2 ModelConsts (FNV-1 0x013430ac, 96 B / 0x60, slot 18) */
typedef struct rt7_ubo_model_consts {
    alignas(16) rt7_mat4_t uModelMatrix;                  /* +0x000 (64 B, align 16) */
    rt7_vec4_t             uPointLightIndicesClampLimits; /* +0x040 (16 B, align 16) */
    float                  uPointLightIndicesLevel;       /* +0x050 ( 4 B, align  4) */
    float                  uModelConsts_spare1;           /* +0x054 ( 4 B, align  4) */
    float                  uModelConsts_spare2;           /* +0x058 ( 4 B, align  4) */
    float                  uModelConsts_spare3;           /* +0x05C ( 4 B, align  4) */
} rt7_ubo_model_consts_t;

_Static_assert(sizeof(rt7_ubo_model_consts_t) == 96, "ModelConsts must be 96 B");
_Static_assert(alignof(rt7_ubo_model_consts_t) == 16, "ModelConsts align 16");
_Static_assert(offsetof(rt7_ubo_model_consts_t, uPointLightIndicesClampLimits) == 0x040, "clampLimits");
_Static_assert(offsetof(rt7_ubo_model_consts_t, uPointLightIndicesLevel)       == 0x050, "level");

/* 2.3 TerrainConsts (FNV-1 0x9a1f3608, 128 B / 0x80, slot 18) */
typedef struct rt7_ubo_terrain_consts {
    alignas(16) rt7_mat4_t uModelMatrix;                   /* +0x000 (64 B, align 16) */
    float                  uFade;                          /* +0x040 ( 4 B, align  4) */
    float                  uPointLightIndicesLevel;        /* +0x044 ( 4 B, align  4) */
    float                  uGridSize;                      /* +0x048 ( 4 B, align  4) */
    float                  uTerrainConsts_Spare1;          /* +0x04C ( 4 B, align  4) */
    rt7_vec4_t             uPointLightIndicesClampLimits;  /* +0x050 (16 B, align 16) */
    rt7_vec4_t             uAtlasMeta;                     /* +0x060 (16 B, align 16) */
    rt7_vec4_t             uStippleTransparencyClipParams; /* +0x070 (16 B, align 16; appended by fn_100bea480) */
} rt7_ubo_terrain_consts_t;

_Static_assert(sizeof(rt7_ubo_terrain_consts_t) == 128, "TerrainConsts must be 128 B");
_Static_assert(alignof(rt7_ubo_terrain_consts_t) == 16, "TerrainConsts align 16");
_Static_assert(offsetof(rt7_ubo_terrain_consts_t, uPointLightIndicesClampLimits)  == 0x050, "clampLimits");
_Static_assert(offsetof(rt7_ubo_terrain_consts_t, uStippleTransparencyClipParams) == 0x070, "stippleClip");

/* 2.4 WaterShaderConsts (FNV-1 0x88f8d181, 64 B / 0x40, slot 23) */
typedef struct rt7_ubo_water_shader_consts {
    alignas(16) rt7_mat4_t uModelMatrix;                   /* +0x000 (64 B, align 16) */
} rt7_ubo_water_shader_consts_t;

_Static_assert(sizeof(rt7_ubo_water_shader_consts_t) == 64, "WaterShaderConsts must be 64 B");
_Static_assert(alignof(rt7_ubo_water_shader_consts_t) == 16, "WaterShaderConsts align 16");

/* 2.5 SunlightShadows (FNV-1 0x36f51266, 720 B / 0x2D0, slot dynamic+0x310; 4 cascades) */
#define RT7_SUNLIGHT_SHADOW_CASCADES 4

typedef struct rt7_ubo_sunlight_shadows {
    alignas(16) rt7_mat4_t uSunlightViewMatrix;                                        /* +0x000 ( 64 B, align 16) */
    rt7_vec4_t             uCascadeFrustumViewDepths;                                  /* +0x040 ( 16 B, align 16) */
    rt7_vec4_t             uMappingParams;                                             /* +0x050 ( 16 B, align 16) */
    rt7_vec4_t             uSunlightFadeAttenParams;                                   /* +0x060 ( 16 B, align 16) */
    rt7_vec4_t             uSunlightProjTexMatScale[RT7_SUNLIGHT_SHADOW_CASCADES];     /* +0x070 ( 64 B, stride 16) */
    rt7_vec4_t             uSunlightProjTexMatOffset[RT7_SUNLIGHT_SHADOW_CASCADES];    /* +0x0B0 ( 64 B, stride 16) */
    rt7_mat4_t             uSunlightViewProjTexMatrix[RT7_SUNLIGHT_SHADOW_CASCADES];   /* +0x0F0 (256 B, stride 64) */
    rt7_vec4_t             uCascadeWorldBoundingSpheres[RT7_SUNLIGHT_SHADOW_CASCADES]; /* +0x1F0 ( 64 B, stride 16) */
    rt7_vec4_t             uCascadeMinAtlasExtents[RT7_SUNLIGHT_SHADOW_CASCADES];      /* +0x230 ( 64 B, stride 16) */
    rt7_vec4_t             uCascadeMaxAtlasExtents[RT7_SUNLIGHT_SHADOW_CASCADES];      /* +0x270 ( 64 B, stride 16) */
    rt7_vec4_t             uCascadeSplitSelectionFlags;                                /* +0x2B0 ( 16 B, align 16) */
    float                  uSunlightShadowsDummy[3];                                   /* +0x2C0 ( 12 B, align 16) */
    float                  uLowShadowQualityDepth;                                     /* +0x2CC (  4 B, packs after vec3!) */
} rt7_ubo_sunlight_shadows_t;

_Static_assert(sizeof(rt7_ubo_sunlight_shadows_t) == 720, "SunlightShadows must be 720 B");
_Static_assert(alignof(rt7_ubo_sunlight_shadows_t) == 16, "SunlightShadows align 16");
_Static_assert(offsetof(rt7_ubo_sunlight_shadows_t, uSunlightViewProjTexMatrix)  == 0x0F0, "viewProjTex");
_Static_assert(offsetof(rt7_ubo_sunlight_shadows_t, uCascadeSplitSelectionFlags) == 0x2B0, "splitFlags");
_Static_assert(offsetof(rt7_ubo_sunlight_shadows_t, uSunlightShadowsDummy)       == 0x2C0, "dummyVec3");
_Static_assert(offsetof(rt7_ubo_sunlight_shadows_t, uLowShadowQualityDepth)      == 0x2CC, "lowQualityDepth");
```

### 3.4 Master Index of All 25 Named GLSL UBOs + 6 Bonus UBOs

| # | UBO Block Name | FNV-1 32-bit Hash | `std140` Size | Binding Slot(s) | Array / Assembly Notes |
|---:|---|---|---:|---|---|
| 1 | `ViewTransforms` *(Core 5)* | `0x376f8fc1` | **400 B** (`0x190`) | `dynamic(subsystem+0x1e8)`, `18` | Fixed layout (no arrays). Upload size 400 B verified at fn_100cf7d70. |
| 2 | `ModelConsts` *(Core 5)* | `0x013430ac` | **96 B** (`0x60`) | `18` | Fixed layout (no arrays). |
| 3 | `TerrainConsts` *(Core 5)* | `0x9a1f3608` | **128 B** (`0x80`) | `18` | Fixed layout; fn_100bea480 unconditionally appends uStippleTransparencyClipParams (vec4) before UNIFORM_BUFFER_END. |
| 4 | `WaterShaderConsts` *(Core 5)* | `0x88f8d181` | **64 B** (`0x40`) | `23` | Fixed layout (single mat4). |
| 5 | `SunlightShadows` *(Core 5)* | `0x36f51266` | **720 B** (`0x2D0`) | `dynamic(subsystem+0x310)` | Compile-time constant MAX_SHADOW_CASCADES = 4 verified from fn_100c8d220 (emits literal 4 for all 6 cascade arrays). |
| 6 | `BatchConsts` | `0x0a41be53` | **64 B** (`0x40`) | `19` | Fixed layout; fn_100c513d0 unconditionally appends uStippleTransparencyClipParams (vec4) before UNIFORM_BUFFER_END. |
| 7 | `BilloardConsts` | `0xd9330644` | **96 B** (`0x60`) | `19` | Fixed layout (note original spelling 'BilloardConsts' preserved in binary & hash 0xd9330644). fn_100c41c50 appends only UNIFORM_BUFFER_END. |
| 8 | `CausticsConsts` | `0x5adf6a46` | **144 B** (`0x90`) | `dynamic(subsystem+0x2a0)` | Fixed layout (no arrays). |
| 9 | `CubeMapBlendConsts` | `0x533f80b9` | **16 B** (`0x10`) | `dynamic(subsystem+0x70)` | Fixed layout (16 B upload verified at fn_100cebb80). |
| 10 | `DebugConsts` | `0x183240e6` | **64 B** (`0x40`) | `dynamic(subsystem+0x38)` | Fixed layout (no arrays). |
| 11 | `GlobalEnvMappingConsts` | `0xbb307621` | **16 B** (`0x10`) | `dynamic(subsystem+0x70)` | Fixed layout (single vec4). |
| 12 | `IrradianceSHCoefs` | `0x7e0bcbd4` | **112 B** (`0x70`) | `dynamic(subsystem+0xb0)` | Fixed constant IRRADIANCE_COEFFICIENT_TERMS = 7 (L0/L1/L2 spherical harmonic irradiance terms). |
| 13 | `ParticleConsts` | `0x603382c3` | **1056 B** (`0x420`) | `19` | Compile-time constants MAX_LOCALSPACE_EMITTERS_PER_BATCH = 8 and MAX_UV_SCROLL_EMITTERS_PER_BATCH = 8 verified from fn_100c2aa70. Note std140 array stride rounds uvec2[8] elements to 16 B each. |
| 14 | `PlanarReflectionConsts` | `0x7e338ee6` | **16 B** (`0x10`) | `dynamic(subsystem+0x3e0)` | Fixed layout (no arrays). |
| 15 | `PointLightIndices` | `0xc400053a` | **512 B** (`0x200`) | `5`, `dynamic(subsystem+0x68)` | Fixed 32 vec4 entries (uPointLightData[32] = 512 B). |
| 16 | `PointLightShadows` | `0x96bb1bc6` | **592 B** (`0x250`) | `dynamic(subsystem+0x500)` | Compile-time constant 4 shadow-casting point lights verified from fn_100c94fb0 (uPointLightSMConsts[4]). |
| 17 | `SkyBoxConsts` | `0x6c3634e7` | **176 B** (`0xB0`) | `18` | Fixed layout (GLSL bool is 4 B in std140). |
| 18 | `StippleCutoutConsts` | `0xdebce74c` | **32 B** (`0x20`) | `dynamic(subsystem+0x80)` | Fixed layout (2 vec4s). |
| 19 | `Sunlight` | `0xb3733beb` | **48 B** (`0x30`) | `dynamic(subsystem+0x130)` | Fixed layout. Crucial std140 packing: float uDummy packs at +0x2C immediately after vec3 uSunColour (+0x20..+0x2B), yielding 48 B total. |
| 20 | `VertexTransformData` | `0xa0a42e55` | **7568 B** (`0x1D90`) | `20`, `18` | Compile-time constants verified from fn_100c959b0: uBoneTransforms[387] (0x183 = 129 bones x 3 vec4 affine rows), uLabelDeltas[65] (0x41), uBillboardLabelTransforms[20] (0x14). |
| 21 | `WaterCommonConsts` | `0x90c85e59` | **48 B** (`0x30`) | `dynamic(subsystem+0x70)` | Fixed layout (3 vec4s). |
| 22 | `WaterEmissiveConsts` | `0x240172e3` | **64 B** (`0x40`) | `dynamic(subsystem+0x90)` | Fixed layout (64 B). |
| 23 | `WaterExtinctionFoamConsts` | `0x022a3330` | **64 B** (`0x40`) | `dynamic(subsystem+0x80)` | Fixed layout (64 B). |
| 24 | `WaterNormalMapSamplingParams` | `0x094e6b06` | **112 B** (`0x70`) | `dynamic(subsystem+0x314)` | Fixed 3-layer normal + 3-layer macro normal sampling weights (7 vec4s = 112 B). |
| 25 | `WaterNormalMapTexCoordParams` | `0x8252cbff` | **576 B** (`0x240`) | `dynamic(subsystem+0x310)` | Fixed 3 + 3 NormalMapTexCoordParams structs (96 B each due to mat2 32 B std140 column padding -> 576 B total). |
| 26 | `VolumetricScatteringConsts` *(Bonus)* | `0x15fa7843` | *(external)* | `18`, `19`, `20`, `21`, `22` | Bound across models (slot 21), billboards (slot 20), water (slot 22), particles (slot 18), and volumetric resolve passes (slot 19). GLSL block body resides outside the 25-block export slice. |
| 27 | `TemporalReprojectionConsts` *(Bonus)* | `0x7fdd7457` | **96 B** (`0x60`) | `19` | Bound in volumetric temporal reprojection pass (fn_100cf7d70); exact 96 B (0x60) upload observed (pass_state+0x2f0..0x34f = 64 B prev-view-proj mat4 + 32 B temporal blend/history flags). |
| 28 | `BilateralBlur` *(Bonus)* | `0xe88a214c` | **16 B** (`0x10`) | `0` | Bound in volumetric bilateral blur pass (fn_100cf7d70); 16 B (1 vec4) upload observed: {invWidth/0, 0/invHeight, depthThreshold, 0.0}. |
| 29 | `DepthDownsampleConsts` *(Bonus)* | `0xbfd05dd6` | *(external)* | `(unobserved)` | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |
| 30 | `SSAOConsts` *(Bonus)* | `0xd8d9a4bb` | *(external)* | `(unobserved)` | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |
| 31 | `GeometryBlurConsts` *(Bonus)* | `0x33fd173a` | *(external)* | `(unobserved)` | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |

### 3.5 Complete Field-by-Field `std140` Layout Tables (All 25 Named GLSL UBOs)

#### `ViewTransforms` — **400 B** (`0x190`), Hash `0x376f8fc1`, Slot(s): `dynamic(subsystem+0x1e8)`, `18`
- **Provenance**: cstring `0x10110ba34`; binder(s): `0x100cd9af0`, `0x100cf7d70`.
- **Notes**: Fixed layout (no arrays). Upload size 400 B verified at fn_100cf7d70.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uCameraPosition` | `vec3` | `float[3]` | 12 | 16 | — |
| 16 | `0x010` | `uViewMatrix` | `mat4` | `float[4][4]` | 64 | 16 | `+4 B` implicit pad before |
| 80 | `0x050` | `uInvViewMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 144 | `0x090` | `uProjectionMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 208 | `0x0D0` | `uViewProjMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 272 | `0x110` | `uInvViewProjMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 336 | `0x150` | `uZBufferParams` | `vec4` | `float[4]` | 16 | 16 | — |
| 352 | `0x160` | `uViewportLookupScale` | `vec4` | `float[4]` | 16 | 16 | — |
| 368 | `0x170` | `uViewportOffsetScale` | `vec4` | `float[4]` | 16 | 16 | — |
| 384 | `0x180` | `uFullScreenLookupScale` | `vec4` | `float[4]` | 16 | 16 | — |

#### `ModelConsts` — **96 B** (`0x60`), Hash `0x013430ac`, Slot(s): `18`
- **Provenance**: cstring `0x1010f362d`; binder(s): `0x100c51040`.
- **Notes**: Fixed layout (no arrays).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uModelMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uPointLightIndicesClampLimits` | `vec4` | `float[4]` | 16 | 16 | — |
| 80 | `0x050` | `uPointLightIndicesLevel` | `float` | `float` | 4 | 4 | — |
| 84 | `0x054` | `uModelConsts_spare1` | `float` | `float` | 4 | 4 | — |
| 88 | `0x058` | `uModelConsts_spare2` | `float` | `float` | 4 | 4 | — |
| 92 | `0x05C` | `uModelConsts_spare3` | `float` | `float` | 4 | 4 | — |

#### `TerrainConsts` — **128 B** (`0x80`), Hash `0x9a1f3608`, Slot(s): `18`
- **Provenance**: cstring `0x1010f2b8c`, GLSL assembler `0x100bea480`; binder(s): `0x100bea2f0`.
- **Notes**: Fixed layout; fn_100bea480 unconditionally appends uStippleTransparencyClipParams (vec4) before UNIFORM_BUFFER_END.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uModelMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uFade` | `float` | `float` | 4 | 4 | — |
| 68 | `0x044` | `uPointLightIndicesLevel` | `float` | `float` | 4 | 4 | — |
| 72 | `0x048` | `uGridSize` | `float` | `float` | 4 | 4 | — |
| 76 | `0x04C` | `uTerrainConsts_Spare1` | `float` | `float` | 4 | 4 | — |
| 80 | `0x050` | `uPointLightIndicesClampLimits` | `vec4` | `float[4]` | 16 | 16 | — |
| 96 | `0x060` | `uAtlasMeta` | `vec4` | `float[4]` | 16 | 16 | — |
| 112 | `0x070` | `uStippleTransparencyClipParams` | `vec4` | `float[4]` | 16 | 16 | — |

#### `WaterShaderConsts` — **64 B** (`0x40`), Hash `0x88f8d181`, Slot(s): `23`
- **Provenance**: cstring `0x1010f3e55`; binder(s): `0x100bf1560`.
- **Notes**: Fixed layout (single mat4).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uModelMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |

#### `SunlightShadows` — **720 B** (`0x2D0`), Hash `0x36f51266`, Slot(s): `dynamic(subsystem+0x310)`
- **Provenance**: cstring `0x1010f4362`, GLSL assembler `0x100c8d220`; binder(s): `0x100d02a20`.
- **Notes**: Compile-time constant MAX_SHADOW_CASCADES = 4 verified from fn_100c8d220 (emits literal 4 for all 6 cascade arrays).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uSunlightViewMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uCascadeFrustumViewDepths` | `vec4` | `float[4]` | 16 | 16 | — |
| 80 | `0x050` | `uMappingParams` | `vec4` | `float[4]` | 16 | 16 | — |
| 96 | `0x060` | `uSunlightFadeAttenParams` | `vec4` | `float[4]` | 16 | 16 | — |
| 112 | `0x070` | `uSunlightProjTexMatScale` | `vec4[4]` | `float[4][4]` | 64 | 16 | stride `16 B` |
| 176 | `0x0B0` | `uSunlightProjTexMatOffset` | `vec4[4]` | `float[4][4]` | 64 | 16 | stride `16 B` |
| 240 | `0x0F0` | `uSunlightViewProjTexMatrix` | `mat4[4]` | `float[4][4][4]` | 256 | 16 | stride `64 B` |
| 496 | `0x1F0` | `uCascadeWorldBoundingSpheres` | `vec4[4]` | `float[4][4]` | 64 | 16 | stride `16 B` |
| 560 | `0x230` | `uCascadeMinAtlasExtents` | `vec4[4]` | `float[4][4]` | 64 | 16 | stride `16 B` |
| 624 | `0x270` | `uCascadeMaxAtlasExtents` | `vec4[4]` | `float[4][4]` | 64 | 16 | stride `16 B` |
| 688 | `0x2B0` | `uCascadeSplitSelectionFlags` | `vec4` | `float[4]` | 16 | 16 | — |
| 704 | `0x2C0` | `uSunlightShadowsDummy` | `vec3` | `float[3]` | 12 | 16 | — |
| 716 | `0x2CC` | `uLowShadowQualityDepth` | `float` | `float` | 4 | 4 | — |

#### `BatchConsts` — **64 B** (`0x40`), Hash `0x0a41be53`, Slot(s): `19`
- **Provenance**: cstring `0x1010f3527`, GLSL assembler `0x100c513d0`; binder(s): `0x100c51040`.
- **Notes**: Fixed layout; fn_100c513d0 unconditionally appends uStippleTransparencyClipParams (vec4) before UNIFORM_BUFFER_END.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uTint` | `vec4` | `float[4]` | 16 | 16 | — |
| 16 | `0x010` | `uHighlightScale` | `float` | `float` | 4 | 4 | — |
| 20 | `0x014` | `uVertexScale` | `float` | `float` | 4 | 4 | — |
| 24 | `0x018` | `uFade` | `float` | `float` | 4 | 4 | — |
| 28 | `0x01C` | `uAlphaTestThreshold` | `float` | `float` | 4 | 4 | — |
| 32 | `0x020` | `uAtlasMeta` | `vec4` | `float[4]` | 16 | 16 | — |
| 48 | `0x030` | `uStippleTransparencyClipParams` | `vec4` | `float[4]` | 16 | 16 | — |

#### `BilloardConsts` — **96 B** (`0x60`), Hash `0xd9330644`, Slot(s): `19`
- **Provenance**: cstring `0x1010f33dd`, GLSL assembler `0x100c41c50`; binder(s): `0x100c41a10`.
- **Notes**: Fixed layout (note original spelling 'BilloardConsts' preserved in binary & hash 0xd9330644). fn_100c41c50 appends only UNIFORM_BUFFER_END.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uModelMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uFade` | `float` | `float` | 4 | 4 | — |
| 68 | `0x044` | `uAlphaTestThreshold` | `float` | `float` | 4 | 4 | — |
| 72 | `0x048` | `uBilloardConsts_Spare1` | `float` | `float` | 4 | 4 | — |
| 76 | `0x04C` | `uBilloardConsts_Spare2` | `float` | `float` | 4 | 4 | — |
| 80 | `0x050` | `uAtlasMeta` | `vec4` | `float[4]` | 16 | 16 | — |

#### `CausticsConsts` — **144 B** (`0x90`), Hash `0x5adf6a46`, Slot(s): `dynamic(subsystem+0x2a0)`
- **Provenance**: cstring `0x1010fd2b9`; binder(s): `0x100ce8d80`.
- **Notes**: Fixed layout (no arrays).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uCausticsViewProjMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uCausticsMapSize` | `vec4` | `float[4]` | 16 | 16 | — |
| 80 | `0x050` | `uCausticsComputeResolution` | `vec4` | `float[4]` | 16 | 16 | — |
| 96 | `0x060` | `uCausticsFade` | `vec4` | `float[4]` | 16 | 16 | — |
| 112 | `0x070` | `uCausticsScale` | `float` | `float` | 4 | 4 | — |
| 116 | `0x074` | `uCausticsRefractionScale` | `float` | `float` | 4 | 4 | — |
| 120 | `0x078` | `uCausticsPlaneHeight` | `float` | `float` | 4 | 4 | — |
| 124 | `0x07C` | `uCausticsConsts_pad1` | `float` | `float` | 4 | 4 | — |
| 128 | `0x080` | `uCausticsOverWaterFade` | `vec2` | `float[2]` | 8 | 8 | — |
| 136 | `0x088` | `uCausticsConsts_Pad1` | `float` | `float` | 4 | 4 | — |
| 140 | `0x08C` | `uCausticsConsts_Pad2` | `float` | `float` | 4 | 4 | — |

#### `CubeMapBlendConsts` — **16 B** (`0x10`), Hash `0x533f80b9`, Slot(s): `dynamic(subsystem+0x70)`
- **Provenance**: cstring `0x1010f7812`; binder(s): `0x100cebb80`.
- **Notes**: Fixed layout (16 B upload verified at fn_100cebb80).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uCubemapFace` | `int` | `int32_t` | 4 | 4 | — |
| 4 | `0x004` | `uLerpValue` | `float` | `float` | 4 | 4 | — |
| 8 | `0x008` | `uCubeMapBlendConsts_Pad1` | `float` | `float` | 4 | 4 | — |
| 12 | `0x00C` | `uCubeMapBlendConsts_Pad2` | `float` | `float` | 4 | 4 | — |

#### `DebugConsts` — **64 B** (`0x40`), Hash `0x183240e6`, Slot(s): `dynamic(subsystem+0x38)`
- **Provenance**: cstring `0x1010fd6e7`; binder(s): `0x100ce9690`.
- **Notes**: Fixed layout (no arrays).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uDebugMode` | `int` | `int32_t` | 4 | 4 | — |
| 4 | `0x004` | `uDebugEmissiveScale` | `float` | `float` | 4 | 4 | — |
| 8 | `0x008` | `uDebugEmissiveMaskMultiplier` | `float` | `float` | 4 | 4 | — |
| 12 | `0x00C` | `uDebugMaterialHighlight` | `float` | `float` | 4 | 4 | — |
| 16 | `0x010` | `uDebugInstanceColour` | `vec4` | `float[4]` | 16 | 16 | — |
| 32 | `0x020` | `uDebugTexelDensity` | `vec4` | `float[4]` | 16 | 16 | — |
| 48 | `0x030` | `uDebugTerrainSpecular` | `vec4` | `float[4]` | 16 | 16 | — |

#### `GlobalEnvMappingConsts` — **16 B** (`0x10`), Hash `0xbb307621`, Slot(s): `dynamic(subsystem+0x70)`
- **Provenance**: cstring `0x1010fd951`; binder(s): `0x100cea250`.
- **Notes**: Fixed layout (single vec4).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uGlobalEnvironmentMappingParams` | `vec4` | `float[4]` | 16 | 16 | — |

#### `IrradianceSHCoefs` — **112 B** (`0x70`), Hash `0x7e0bcbd4`, Slot(s): `dynamic(subsystem+0xb0)`
- **Provenance**: cstring `0x1010f47d2`; binder(s): `0x100cec8a0`.
- **Notes**: Fixed constant IRRADIANCE_COEFFICIENT_TERMS = 7 (L0/L1/L2 spherical harmonic irradiance terms).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uIrradianceSHCoefs` | `vec4[7]` | `float[7][4]` | 112 | 16 | stride `16 B` |

#### `ParticleConsts` — **1056 B** (`0x420`), Hash `0x603382c3`, Slot(s): `19`
- **Provenance**: cstring `0x1010f30f9`, GLSL assembler `0x100c2aa70`; binder(s): `0x100c292b0`.
- **Notes**: Compile-time constants MAX_LOCALSPACE_EMITTERS_PER_BATCH = 8 and MAX_UV_SCROLL_EMITTERS_PER_BATCH = 8 verified from fn_100c2aa70. Note std140 array stride rounds uvec2[8] elements to 16 B each.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uParticleInvSoftScale` | `float` | `float` | 4 | 4 | — |
| 4 | `0x004` | `uParticleConsts_Spare0` | `float` | `float` | 4 | 4 | — |
| 8 | `0x008` | `uParticleConsts_Spare1` | `float` | `float` | 4 | 4 | — |
| 12 | `0x00C` | `uParticleConsts_Spare2` | `float` | `float` | 4 | 4 | — |
| 16 | `0x010` | `uAtlasMeta` | `vec4` | `float[4]` | 16 | 16 | — |
| 32 | `0x020` | `uParticleEmitterTransformRanges` | `uvec2[8]` | `rt7_std140_uvec2_elem_t[8]` | 128 | 16 | stride `16 B` |
| 160 | `0x0A0` | `uParticleEmitterTransforms` | `mat4[8]` | `float[8][4][4]` | 512 | 16 | stride `64 B` |
| 672 | `0x2A0` | `uParticleEmitterUVScrollRanges` | `uvec2[8]` | `rt7_std140_uvec2_elem_t[8]` | 128 | 16 | stride `16 B` |
| 800 | `0x320` | `uParticleEmitterUVScrollRegionOffsetAndSize` | `vec4[8]` | `float[8][4]` | 128 | 16 | stride `16 B` |
| 928 | `0x3A0` | `uParticleEmitterUVScrollRateAndRadialFalloff` | `vec4[8]` | `float[8][4]` | 128 | 16 | stride `16 B` |

#### `PlanarReflectionConsts` — **16 B** (`0x10`), Hash `0x7e338ee6`, Slot(s): `dynamic(subsystem+0x3e0)`
- **Provenance**: cstring `0x1010f39e1`; binder(s): `0x100d00340`.
- **Notes**: Fixed layout (no arrays).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uWaterReflectionMapContribution` | `float` | `float` | 4 | 4 | — |
| 4 | `0x004` | `uWaterReflectionStrength` | `float` | `float` | 4 | 4 | — |
| 8 | `0x008` | `uPlanarReflectionConsts_pad1` | `float` | `float` | 4 | 4 | — |
| 12 | `0x00C` | `uPlanarReflectionConsts_pad2` | `float` | `float` | 4 | 4 | — |

#### `PointLightIndices` — **512 B** (`0x200`), Hash `0xc400053a`, Slot(s): `5`, `dynamic(subsystem+0x68)`
- **Provenance**: cstring `0x1010f4d27`; binder(s): `0x100c51040`, `0x100bea2f0`, `0x100cfe520`.
- **Notes**: Fixed 32 vec4 entries (uPointLightData[32] = 512 B).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uPointLightData` | `vec4[32]` | `float[32][4]` | 512 | 16 | stride `16 B` |

#### `PointLightShadows` — **592 B** (`0x250`), Hash `0x96bb1bc6`, Slot(s): `dynamic(subsystem+0x500)`
- **Provenance**: cstring `0x1010f50ab`, GLSL assembler `0x100c94fb0`; binder(s): `0x100d01fe0`.
- **Notes**: Compile-time constant 4 shadow-casting point lights verified from fn_100c94fb0 (uPointLightSMConsts[4]).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uPointLightSMConsts` | `PointLightSMConsts[4]` | `rt7_PointLightSMConsts_t[4]` | 576 | 16 | stride `144 B` |
| 576 | `0x240` | `uPointLightSMMaxViewDistance` | `vec4` | `float[4]` | 16 | 16 | — |

#### `SkyBoxConsts` — **176 B** (`0xB0`), Hash `0x6c3634e7`, Slot(s): `18`
- **Provenance**: cstring `0x1010fc3b7`; binder(s): `0x100cd7ef0`.
- **Notes**: Fixed layout (GLSL bool is 4 B in std140).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uProjectionMatrix` | `mat4` | `float[4][4]` | 64 | 16 | — |
| 64 | `0x040` | `uSkyBoxUseFirst` | `bool` | `uint32_t` | 4 | 4 | GLSL `bool` = 4 B in `std140` |
| 68 | `0x044` | `uSkyBoxUseSecond` | `bool` | `uint32_t` | 4 | 4 | GLSL `bool` = 4 B in `std140` |
| 72 | `0x048` | `uSkyBoxInterpolant` | `float` | `float` | 4 | 4 | — |
| 76 | `0x04C` | `uExposure` | `float` | `float` | 4 | 4 | — |
| 80 | `0x050` | `uGradientHandles` | `vec4` | `float[4]` | 16 | 16 | — |
| 96 | `0x060` | `uGradientEasings` | `vec4` | `float[4]` | 16 | 16 | — |
| 112 | `0x070` | `uGradientColours` | `mat4` | `float[4][4]` | 64 | 16 | — |

#### `StippleCutoutConsts` — **32 B** (`0x20`), Hash `0xdebce74c`, Slot(s): `dynamic(subsystem+0x80)`
- **Provenance**: cstring `0x1010fc5be`; binder(s): `0x100cd82d0`.
- **Notes**: Fixed layout (2 vec4s).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uStippleCutoutPosDepthVisibility` | `vec4` | `float[4]` | 16 | 16 | — |
| 16 | `0x010` | `uStippleCutoutStartRangeAndMinAlpha` | `vec4` | `float[4]` | 16 | 16 | — |

#### `Sunlight` — **48 B** (`0x30`), Hash `0xb3733beb`, Slot(s): `dynamic(subsystem+0x130)`
- **Provenance**: cstring `0x1010f4709`; binder(s): `0x100cffbd0`.
- **Notes**: Fixed layout. Crucial std140 packing: float uDummy packs at +0x2C immediately after vec3 uSunColour (+0x20..+0x2B), yielding 48 B total.

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uInvSunDirection` | `vec3` | `float[3]` | 12 | 16 | — |
| 16 | `0x010` | `uAmbientColour` | `vec3` | `float[3]` | 12 | 16 | `+4 B` implicit pad before |
| 32 | `0x020` | `uSunColour` | `vec3` | `float[3]` | 12 | 16 | `+4 B` implicit pad before |
| 44 | `0x02C` | `uDummy` | `float` | `float` | 4 | 4 | — |

#### `VertexTransformData` — **7568 B** (`0x1D90`), Hash `0xa0a42e55`, Slot(s): `20`, `18`
- **Provenance**: cstring `0x1010f6890`, GLSL assembler `0x100c959b0`; binder(s): `0x100c51040`, `0x100c41a10`.
- **Notes**: Compile-time constants verified from fn_100c959b0: uBoneTransforms[387] (0x183 = 129 bones x 3 vec4 affine rows), uLabelDeltas[65] (0x41), uBillboardLabelTransforms[20] (0x14).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uBoneTransforms` | `vec4[387]` | `float[387][4]` | 6192 | 16 | stride `16 B` |
| 6192 | `0x1830` | `uLabelDeltas` | `vec4[65]` | `float[65][4]` | 1040 | 16 | stride `16 B` |
| 7232 | `0x1C40` | `uBillboardLabelTransforms` | `vec4[20]` | `float[20][4]` | 320 | 16 | stride `16 B` |
| 7552 | `0x1D80` | `uSmoothSkinning` | `float` | `float` | 4 | 4 | — |
| 7556 | `0x1D84` | `uVertexTransformData_Spare1` | `float` | `float` | 4 | 4 | — |
| 7560 | `0x1D88` | `uVertexTransformData_Spare2` | `float` | `float` | 4 | 4 | — |
| 7564 | `0x1D8C` | `uVertexTransformData_Spare3` | `float` | `float` | 4 | 4 | — |

#### `WaterCommonConsts` — **48 B** (`0x30`), Hash `0x90c85e59`, Slot(s): `dynamic(subsystem+0x70)`
- **Provenance**: cstring `0x1010fc6ae`; binder(s): `0x100cdb0a0`.
- **Notes**: Fixed layout (3 vec4s).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uWaterFeatureFlags` | `vec4` | `float[4]` | 16 | 16 | — |
| 16 | `0x010` | `uWaterNormalMapTextureScales_FlowNoiseScale` | `vec4` | `float[4]` | 16 | 16 | — |
| 32 | `0x020` | `uWaterNormalBRDFParams` | `vec4` | `float[4]` | 16 | 16 | — |

#### `WaterEmissiveConsts` — **64 B** (`0x40`), Hash `0x240172e3`, Slot(s): `dynamic(subsystem+0x90)`
- **Provenance**: cstring `0x1010fc796`; binder(s): `0x100cdb680`.
- **Notes**: Fixed layout (64 B).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uWaterEmissiveColourEmissiveSource` | `vec4` | `float[4]` | 16 | 16 | — |
| 16 | `0x010` | `uEmissiveScale_MapRefractionDepth_EmissiveMapMode_EmissiveMapExists` | `vec4` | `float[4]` | 16 | 16 | — |
| 32 | `0x020` | `uEmissiveFlowSpeed_EmissiveFlowRotation_EmissiveUVScale` | `vec4` | `float[4]` | 16 | 16 | — |
| 48 | `0x030` | `uEmissiveMapScale_EmissiveUVMode` | `vec2` | `float[2]` | 8 | 8 | — |
| 56 | `0x038` | `uEmissiveBlend` | `float` | `float` | 4 | 4 | — |
| 60 | `0x03C` | `uPad1` | `float` | `float` | 4 | 4 | — |

#### `WaterExtinctionFoamConsts` — **64 B** (`0x40`), Hash `0x022a3330`, Slot(s): `dynamic(subsystem+0x80)`
- **Provenance**: cstring `0x1010fc92c`; binder(s): `0x100cdbcf0`.
- **Notes**: Fixed layout (64 B).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uWaterExtinctionRGBDepthMetres` | `vec4` | `float[4]` | 16 | 16 | — |
| 16 | `0x010` | `uWaterExtinctionOpaqueWaterColour` | `vec4` | `float[4]` | 16 | 16 | — |
| 32 | `0x020` | `uWaterExtinctionVisibilityMetres` | `float` | `float` | 4 | 4 | — |
| 36 | `0x024` | `uWaterExtinctionVisibilityMetres_Pad1` | `float` | `float` | 4 | 4 | — |
| 40 | `0x028` | `uWaterExtinctionVisibilityMetres_Pad2` | `float` | `float` | 4 | 4 | — |
| 44 | `0x02C` | `uWaterExtinctionVisibilityMetres_Pad3` | `float` | `float` | 4 | 4 | — |
| 48 | `0x030` | `uWaterFoamScaleFoamDepth` | `vec2` | `float[2]` | 8 | 8 | — |
| 56 | `0x038` | `uWaterFoamConsts_Pad1` | `float` | `float` | 4 | 4 | — |
| 60 | `0x03C` | `uWaterFoamConsts_Pad2` | `float` | `float` | 4 | 4 | — |

#### `WaterNormalMapSamplingParams` — **112 B** (`0x70`), Hash `0x094e6b06`, Slot(s): `dynamic(subsystem+0x314)`
- **Provenance**: cstring `0x1010f38db`; binder(s): `0x100cdc9e0`.
- **Notes**: Fixed 3-layer normal + 3-layer macro normal sampling weights (7 vec4s = 112 B).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uSampleWeight_uvDistortion_sparezw` | `vec4[3]` | `float[3][4]` | 48 | 16 | stride `16 B` |
| 48 | `0x030` | `uMacroSampleWeight_uvDistortion_sparezw` | `vec4[3]` | `float[3][4]` | 48 | 16 | stride `16 B` |
| 96 | `0x060` | `uWaterStillWaterNormalStrength_spareyzw` | `vec4` | `float[4]` | 16 | 16 | — |

#### `WaterNormalMapTexCoordParams` — **576 B** (`0x240`), Hash `0x8252cbff`, Slot(s): `dynamic(subsystem+0x310)`
- **Provenance**: cstring `0x1010f3ce2`; binder(s): `0x100cdc9e0`.
- **Notes**: Fixed 3 + 3 NormalMapTexCoordParams structs (96 B each due to mat2 32 B std140 column padding -> 576 B total).

| Offset | Hex | Field | GLSL Type | C11 Type | Size (B) | Align (B) | Stride / Pad Note |
|---:|---|---|---|---|---:|---:|---|
| 0 | `0x000` | `uWaterNormalMapTexCoordParams` | `NormalMapTexCoordParams[3]` | `rt7_NormalMapTexCoordParams_t[3]` | 288 | 16 | stride `96 B` |
| 288 | `0x120` | `uWaterNormalMapMacroTexCoordParams` | `NormalMapTexCoordParams[3]` | `rt7_NormalMapTexCoordParams_t[3]` | 288 | 16 | stride `96 B` |

### 3.6 Bonus UBOs Discovered in Binders & CString Region

| UBO Block Name | FNV-1 Hash | Observed Size | Binding Slot(s) | Binder VA(s) | Evidence |
|---|---|---:|---|---|---|
| `VolumetricScatteringConsts` | `0x15fa7843` | *(unexported)* | `18`, `19`, `20`, `21`, `22` | `0x100c51040`, `0x100c41a10`, `0x100bf1560`, `0x100c292b0`, `0x100cf7d70` | Bound across models (slot 21), billboards (slot 20), water (slot 22), particles (slot 18), and volumetric resolve passes (slot 19). GLSL block body resides outside the 25-block export slice. |
| `TemporalReprojectionConsts` | `0x7fdd7457` | **96 B** | `19` | `0x100cf7d70` | Bound in volumetric temporal reprojection pass (fn_100cf7d70); exact 96 B (0x60) upload observed (pass_state+0x2f0..0x34f = 64 B prev-view-proj mat4 + 32 B temporal blend/history flags). |
| `BilateralBlur` | `0xe88a214c` | **16 B** | `0` | `0x100cf7d70` | Bound in volumetric bilateral blur pass (fn_100cf7d70); 16 B (1 vec4) upload observed: {invWidth/0, 0/invHeight, depthThreshold, 0.0}. |
| `DepthDownsampleConsts` | `0xbfd05dd6` | *(unexported)* | `(unobserved)` | *(cstring only)* | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |
| `SSAOConsts` | `0xd8d9a4bb` | *(unexported)* | `(unobserved)` | *(cstring only)* | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |
| `GeometryBlurConsts` | `0x33fd173a` | *(unexported)* | `(unobserved)` | *(cstring only)* | Named UBO string observed in binary cstring region; GLSL block definition not in the 25-block export slice. |

---

## 4. `std140` -> Metal (MSL) & Vulkan Migration Subtleties

Translating RuneTek 7's 25 `std140` UBOs and `0xC0` deferred command stream to **Metal (Apple Silicon)** or **Vulkan (MoltenVK)** exposes six critical ABI and convention traps that will silently corrupt rendering if overlooked:

1. **`vec3` + Trailing Scalar Packing (`Sunlight`, `SunlightShadows`)**:
   - In OpenGL/Vulkan `std140`, `vec3` has alignment 16 B and size **12 B**, allowing a trailing 4-byte `float` to pack into the remaining 4 bytes (`+0x0C`).
   - Verified in **`Sunlight`** (`uSunColour` at `+0x20..+0x2B`, `uDummy` at `+0x2C`, total **48 B**) and **`SunlightShadows`** (`uSunlightShadowsDummy` at `+0x2C0..+0x2CB`, `uLowShadowQualityDepth` at `+0x2CC`, total **720 B**).
   - **MSL Pitfall**: Metal's `float3` has `sizeof(float3) == 16`! Declaring `float3 uSunlightShadowsDummy; float uLowShadowQualityDepth;` in MSL places `uLowShadowQualityDepth` at `+0x2D0` instead of `+0x2CC` (bloating the buffer to 736 B and reading garbage). **Fix**: Use `packed_float3` (with manual 16 B alignment before it) or declare a `float4` and access `.xyz` / `.w` (which `SPIRV-Cross` does automatically when compiling `std140` SPIR-V to MSL).
2. **Array Element 16-Byte Stride Rounding (`ParticleConsts`)**:
   - In `std140`, every array element's stride is rounded up to a multiple of `vec4` (16 B). Therefore `uvec2 uParticleEmitterTransformRanges[8]` and `uvec2 uParticleEmitterUVScrollRanges[8]` occupy **128 B each** (`8 * 16 B`, with 8 bytes of padding after every `uvec2`), bringing `ParticleConsts` to **1,056 B** (not 928 B).
   - **MSL Pitfall**: MSL `uint2[8]` is tightly packed at 8 B stride (64 B). **Fix**: Wrap array elements in a 16-byte struct `struct alignas(16) { uint2 v; uint2 _pad; }` or use `uint4[8]` and read `.xy`.
3. **`mat2` Column Padding (`WaterNormalMapTexCoordParams`)**:
   - In `std140`, a column-major `mat2` is stored as an array of 2 `vec2` columns, each padded to 16 B -> **32 B per `mat2`** (not 16 B). Each `NormalMapTexCoordParams` struct is therefore **96 B** (`2 * vec4 + 2 * mat2`), making `WaterNormalMapTexCoordParams` **576 B**.
   - **MSL Pitfall**: MSL `float2x2` is 16 B (2 x 8 B). **Fix**: Represent each `mat2` as `float4[2]` (using `.xy` of each column) or let `SPIRV-Cross` emit padded matrix wrappers.
4. **GLSL `bool` Width (`SkyBoxConsts`)**:
   - `uSkyBoxUseFirst` and `uSkyBoxUseSecond` are 4-byte `uint32_t` values (`0` or non-zero) in `std140` at `+0x40` and `+0x44`, NOT 1-byte C/MSL `bool`s.
5. **NDC Depth Range (`GetDepthInProjectionRange`)**:
   - `ShaderUtils.cpp` (`0x100f60650`) defines `#define GetDepthInProjectionRange(x) (2.0 * (x) - 1.0)` for OpenGL's `[-1, 1]` clip-space Z convention. On Metal and Vulkan (`[0, 1]` NDC Z), override `GetDepthInProjectionRange(x)` to `(x)` and apply the `[0, 1]` Z remap to `ViewTransforms.uProjectionMatrix` / `uViewProjMatrix` / `uInvViewProjMatrix` and `SunlightShadows.uSunlightViewProjTexMatrix[4]`.
6. **Apple Silicon UMA Zero-Copy Ring Buffers & Functor->Encoder Mapping**:
   - All 25 UBOs range from **16 B** (`CubeMapBlendConsts`, `GlobalEnvMappingConsts`, `PlanarReflectionConsts`) to **7,568 B** (`VertexTransformData`), totaling under 12 KiB for a full scene snapshot. On Apple Silicon UMA, triple-buffered `MTLResourceStorageModeShared` ring buffers eliminate `glBufferSubData` / `glFlushMappedBufferRange` (`#48`) staging overhead completely.
   - Because the game thread already emits isolated `0xC0`-byte functors into `FramePacket`, a clean-room Metal HAL replaces the 53 OpenGL functor targets with `MTLCommandBuffer` / `MTLRenderCommandEncoder` / `MTLBlitCommandEncoder` / `MTLComputeCommandEncoder` calls, collapsing the 14 legacy `glUniform*` fallback functors (113 of 183 sites!) into inline `setVertexBytes`/`setFragmentBytes` or ring-buffer UBO updates and replacing the CGL mutex + `GLsync` handshake with a `dispatch_semaphore_t` triple-buffer fence.
