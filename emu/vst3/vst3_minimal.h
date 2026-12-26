#ifndef AMPERO2_VST3_MINIMAL_H
#define AMPERO2_VST3_MINIMAL_H

/* Self-contained, exact Steinberg VST3 C++ ABI declarations for Windows x64.
 * Matches COM_COMPATIBLE=1 layout (identical to Steinberg VST3 SDK 3.7.x).
 * Zero external SDK download required. */

#include <cstdint>
#include <cstring>

#ifndef _WIN32
#  define PLUGIN_API
#  define SMTG_STDMETHODCALLTYPE
#else
#  define PLUGIN_API __declspec(dllexport)
#  define SMTG_STDMETHODCALLTYPE __stdcall
#endif

namespace Steinberg {

using int8    = int8_t;
using uint8   = uint8_t;
using int16   = int16_t;
using uint16  = uint16_t;
using int32   = int32_t;
using uint32  = uint32_t;
using int64   = int64_t;
using uint64  = uint64_t;
using TBool   = uint8_t;
using tresult = int32_t;
using char8   = char;
using char16  = char16_t;
using FIDString = const char*;
using TUID    = int8_t[16];
using UCoord  = int32_t;

static constexpr tresult kResultOk          = 0;
static constexpr tresult kResultTrue        = 0;
static constexpr tresult kResultFalse       = 1;
static constexpr tresult kNoInterface       = static_cast<tresult>(0x80004002L);
static constexpr tresult kInvalidArgument   = static_cast<tresult>(0x80070057L);
static constexpr tresult kNotImplemented    = static_cast<tresult>(0x80004001L);
static constexpr tresult kResultInternalErr = static_cast<tresult>(0x80004005L);

/* COM_COMPATIBLE little-endian TUID constructor matching Steinberg INLINE_UID */
#define AMPERO_VST3_UID(l1, l2, l3, l4) { \
    static_cast<int8_t>((l1) & 0xFF), static_cast<int8_t>(((l1) >> 8) & 0xFF), \
    static_cast<int8_t>(((l1) >> 16) & 0xFF), static_cast<int8_t>(((l1) >> 24) & 0xFF), \
    static_cast<int8_t>(((l2) >> 16) & 0xFF), static_cast<int8_t>(((l2) >> 24) & 0xFF), \
    static_cast<int8_t>((l2) & 0xFF), static_cast<int8_t>(((l2) >> 8) & 0xFF), \
    static_cast<int8_t>(((l3) >> 24) & 0xFF), static_cast<int8_t>(((l3) >> 16) & 0xFF), \
    static_cast<int8_t>(((l3) >> 8) & 0xFF), static_cast<int8_t>((l3) & 0xFF), \
    static_cast<int8_t>(((l4) >> 24) & 0xFF), static_cast<int8_t>(((l4) >> 16) & 0xFF), \
    static_cast<int8_t>(((l4) >> 8) & 0xFF), static_cast<int8_t>((l4) & 0xFF) \
}

inline bool uid_equal(const TUID a, const TUID b) {
    return std::memcmp(a, b, 16) == 0;
}

inline void copy_uid(TUID dst, const TUID src) {
    std::memcpy(dst, src, 16);
}

inline void copy_str8(char8* dst, int max_chars, const char* src) {
    if (!dst || max_chars <= 0) return;
    int i = 0;
    while (src && src[i] && i < max_chars - 1) { dst[i] = src[i]; i++; }
    dst[i] = '\0';
}

inline void copy_str16(char16* dst, int max_chars, const char* src) {
    if (!dst || max_chars <= 0) return;
    int i = 0;
    while (src && src[i] && i < max_chars - 1) { dst[i] = static_cast<char16>(static_cast<unsigned char>(src[i])); i++; }
    dst[i] = 0;
}

/* Core Steinberg IIDs */
static const TUID kIID_FUnknown        = AMPERO_VST3_UID(0x00000000, 0x00000000, 0xC0000000, 0x00000046);
static const TUID kIID_IPluginFactory  = AMPERO_VST3_UID(0x7A4D811C, 0x52114A1F, 0xAED9D2EE, 0x0B43BF9F);
static const TUID kIID_IPluginFactory2 = AMPERO_VST3_UID(0x0007B650, 0xF24B4C0B, 0xA464EDB9, 0xF00B2AB0);
static const TUID kIID_IPluginBase     = AMPERO_VST3_UID(0x22888DDB, 0x156E45AE, 0x8358B348, 0x08190625);
static const TUID kIID_IComponent      = AMPERO_VST3_UID(0xE831FF31, 0xF2D54301, 0x928EBBEE, 0x25697802);
static const TUID kIID_IAudioProcessor = AMPERO_VST3_UID(0x42043F99, 0xB7DA453C, 0xA569E79D, 0x9AAEC33D);
static const TUID kIID_IEditController = AMPERO_VST3_UID(0xDCD7BBE3, 0x7742448D, 0xA874AACC, 0x979C759E);
static const TUID kIID_IPlugView       = AMPERO_VST3_UID(0x5BC32507, 0xD06049EA, 0xA6151B52, 0x2B755B29);
static const TUID kIID_IBStream        = AMPERO_VST3_UID(0xC3BF6EA2, 0x30994752, 0x9B6BF990, 0x1EE33E9B);

class FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE queryInterface(const TUID _iid, void** obj) = 0;
    virtual uint32  SMTG_STDMETHODCALLTYPE addRef() = 0;
    virtual uint32  SMTG_STDMETHODCALLTYPE release() = 0;
};

#pragma pack(push, 8)
struct PFactoryInfo {
    enum { kURLSize = 256, kEmailSize = 128, kNameSize = 64 };
    char8 vendor[kNameSize];
    char8 url[kURLSize];
    char8 email[kEmailSize];
    int32 flags;
};

struct PClassInfo {
    enum { kCategorySize = 32, kNameSize = 64 };
    TUID  cid;
    int32 cardinality;
    char8 category[kCategorySize];
    char8 name[kNameSize];
};

struct PClassInfo2 {
    enum { kCategorySize = 32, kNameSize = 64, kSubCategoriesSize = 128, kVersionSize = 64, kVendorSize = 64 };
    TUID   cid;
    int32  cardinality;
    char8  category[kCategorySize];
    char8  name[kNameSize];
    uint32 classFlags;
    char8  subCategories[kSubCategoriesSize];
    char8  vendor[kVendorSize];
    char8  version[kVersionSize];
    char8  sdkVersion[kVersionSize];
};
#pragma pack(pop)

static constexpr int32 kManyInstances = 0x7FFFFFFF;
static constexpr const char* kVstAudioEffectClass = "Audio Module Class";
static constexpr const char* kVstVersionString    = "VST 3.7.8";
static constexpr int32 kUnicode = 16; /* PFactoryInfo::kUnicode */

class IPluginFactory : public FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE getFactoryInfo(PFactoryInfo* info) = 0;
    virtual int32   SMTG_STDMETHODCALLTYPE countClasses() = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getClassInfo(int32 index, PClassInfo* info) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE createInstance(FIDString cid, FIDString _iid, void** obj) = 0;
};

class IPluginFactory2 : public IPluginFactory {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE getClassInfo2(int32 index, PClassInfo2* info) = 0;
};

class IBStream : public FUnknown {
public:
    enum IStreamSeekMode { kIBSeekSet = 0, kIBSeekCur, kIBSeekEnd };
    virtual tresult SMTG_STDMETHODCALLTYPE read(void* buffer, int32 numBytes, int32* numBytesRead = nullptr) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE write(void* buffer, int32 numBytes, int32* numBytesWritten = nullptr) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE seek(int64 pos, int32 mode, int64* result = nullptr) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE tell(int64* pos) = 0;
};

class IPluginBase : public FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE initialize(FUnknown* context) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE terminate() = 0;
};

struct ViewRect {
    int32 left, top, right, bottom;
};

class IPlugFrame;

class IPlugView : public FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE isPlatformTypeSupported(FIDString type) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE attached(void* parent, FIDString type) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE removed() = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE onWheel(float distance) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE onKeyDown(char16 key, int16 keyCode, int16 modifiers) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE onKeyUp(char16 key, int16 keyCode, int16 modifiers) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getSize(ViewRect* size) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE onSize(ViewRect* newSize) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE onFocus(TBool state) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setFrame(IPlugFrame* frame) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE canResize() = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE checkSizeConstraint(ViewRect* rect) = 0;
};

namespace Vst {

using ParamID            = uint32;
using ParamValue         = double;
using Sample32           = float;
using Sample64           = double;
using SampleRate         = double;
using SpeakerArrangement = uint64;
using MediaType          = int32;
using BusDirection       = int32;
using BusType            = int32;
using IoMode             = int32;
using SymbolicSampleSizes = int32;
using String128          = char16[128];

enum MediaTypes      { kAudio = 0, kEvent = 1 };
enum BusDirections   { kInput = 0, kOutput = 1 };
enum BusTypes        { kMain = 0, kAux = 1 };
enum ProcessModes    { kRealtime = 0, kPrefetch = 1, kOffline = 2 };
enum SampleSizes     { kSample32 = 0, kSample64 = 1 };

static constexpr SpeakerArrangement kSpeakerStereo = 0x3ULL; /* kSpeakerL | kSpeakerR */
static constexpr SpeakerArrangement kSpeakerMono   = 0x4ULL; /* kSpeakerC */
static constexpr uint32 kNoTail = 0;

struct BusInfo {
    MediaType    mediaType;
    BusDirection direction;
    int32        channelCount;
    String128    name;
    BusType      busType;
    uint32       flags;
    enum BusFlags { kDefaultActive = 1 << 0, kIsControlVoltage = 1 << 1 };
};

struct RoutingInfo {
    MediaType mediaType;
    int32     busIndex;
    int32     channel;
};

struct ProcessSetup {
    int32      processMode;
    int32      symbolicSampleSize;
    int32      maxSamplesPerBlock;
    SampleRate sampleRate;
};

struct AudioBusBuffers {
    int32  numChannels;
    uint64 silenceFlags;
    union {
        Sample32** channelBuffers32;
        Sample64** channelBuffers64;
    };
};

class IParamValueQueue : public FUnknown {
public:
    virtual ParamID SMTG_STDMETHODCALLTYPE getParameterId() = 0;
    virtual int32   SMTG_STDMETHODCALLTYPE getPointCount() = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getPoint(int32 index, int32& sampleOffset, ParamValue& value) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE addPoint(int32 sampleOffset, ParamValue value, int32& index) = 0;
};

class IParameterChanges : public FUnknown {
public:
    virtual int32             SMTG_STDMETHODCALLTYPE getParameterCount() = 0;
    virtual IParamValueQueue* SMTG_STDMETHODCALLTYPE getParameterData(int32 index) = 0;
    virtual IParamValueQueue* SMTG_STDMETHODCALLTYPE addParameterData(const ParamID& id, int32& index) = 0;
};

class IEventList;
struct ProcessContext;

struct ProcessData {
    int32              processMode;
    int32              symbolicSampleSize;
    int32              numSamples;
    int32              numInputs;
    int32              numOutputs;
    AudioBusBuffers*   inputs;
    AudioBusBuffers*   outputs;
    IParameterChanges* inputParameterChanges;
    IParameterChanges* outputParameterChanges;
    IEventList*        inputEvents;
    IEventList*        outputEvents;
    ProcessContext*    processContext;
};

struct ParameterInfo {
    ParamID    id;
    String128  title;
    String128  shortTitle;
    String128  units;
    int32      stepCount;
    ParamValue defaultNormalizedValue;
    int32      unitId;
    int32      flags;
    enum ParameterFlags {
        kNoFlags        = 0,
        kCanAutomate    = 1 << 0,
        kIsReadOnly     = 1 << 1,
        kIsWrapAround   = 1 << 2,
        kIsList         = 1 << 3,
        kIsHidden       = 1 << 4,
        kIsProgramChange = 1 << 15,
        kIsBypass       = 1 << 16,
    };
};

class IComponentHandler : public FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE beginEdit(ParamID id) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE performEdit(ParamID id, ParamValue valueNormalized) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE endEdit(ParamID id) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE restartComponent(int32 flags) = 0;
};

class IComponent : public IPluginBase {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE getControllerClassId(TUID classId) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setIoMode(IoMode mode) = 0;
    virtual int32   SMTG_STDMETHODCALLTYPE getBusCount(MediaType type, BusDirection dir) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getBusInfo(MediaType type, BusDirection dir, int32 index, BusInfo& bus) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getRoutingInfo(RoutingInfo& inInfo, RoutingInfo& outInfo) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE activateBus(MediaType type, BusDirection dir, int32 index, TBool state) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setActive(TBool state) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setState(IBStream* state) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getState(IBStream* state) = 0;
};

class IAudioProcessor : public FUnknown {
public:
    virtual tresult SMTG_STDMETHODCALLTYPE setBusArrangements(SpeakerArrangement* inputs, int32 numIns,
                                                                SpeakerArrangement* outputs, int32 numOuts) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE getBusArrangement(BusDirection dir, int32 index, SpeakerArrangement& arr) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE canProcessSampleSize(int32 symbolicSampleSize) = 0;
    virtual uint32  SMTG_STDMETHODCALLTYPE getLatencySamples() = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setupProcessing(ProcessSetup& setup) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE setProcessing(TBool state) = 0;
    virtual tresult SMTG_STDMETHODCALLTYPE process(ProcessData& data) = 0;
    virtual uint32  SMTG_STDMETHODCALLTYPE getTailSamples() = 0;
};

class IEditController : public IPluginBase {
public:
    virtual tresult    SMTG_STDMETHODCALLTYPE setComponentState(IBStream* state) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE setState(IBStream* state) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE getState(IBStream* state) = 0;
    virtual int32      SMTG_STDMETHODCALLTYPE getParameterCount() = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE getParameterInfo(int32 paramIndex, ParameterInfo& info) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE getParamStringByValue(ParamID id, ParamValue valueNormalized, String128 string) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE getParamValueByString(ParamID id, char16* string, ParamValue& valueNormalized) = 0;
    virtual ParamValue SMTG_STDMETHODCALLTYPE normalizedParamToPlain(ParamID id, ParamValue valueNormalized) = 0;
    virtual ParamValue SMTG_STDMETHODCALLTYPE plainParamToNormalized(ParamID id, ParamValue plainValue) = 0;
    virtual ParamValue SMTG_STDMETHODCALLTYPE getParamNormalized(ParamID id) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE setParamNormalized(ParamID id, ParamValue value) = 0;
    virtual tresult    SMTG_STDMETHODCALLTYPE setComponentHandler(IComponentHandler* handler) = 0;
    virtual IPlugView* SMTG_STDMETHODCALLTYPE createView(FIDString name) = 0;
};

} /* namespace Vst */
} /* namespace Steinberg */

#endif /* AMPERO2_VST3_MINIMAL_H */
