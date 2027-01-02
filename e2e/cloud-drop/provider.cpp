// Isolated Windows Cloud Files provider for the runner. No account or network.
#include <windows.h>
#include <cfapi.h>
#include <process.h>

#include <array>
#include <atomic>
#include <cstdio>
#include <filesystem>
#include <stdexcept>
#include <string>

namespace fs = std::filesystem;

static void check(HRESULT result, const char* name) {
    if (FAILED(result)) {
        printf("%s returned %#lx\n", name, static_cast<unsigned long>(result));
        throw std::runtime_error(name);
    }
}

static std::string sample(const char* name) {
    constexpr int repetitions = 4096;
    std::string content;
    for (int i = 0; i < repetitions; ++i) {
        content += name;
        content += "|0123456789\n";
    }
    return content;
}

struct Samples {
    std::array<std::string, 2> bytes{sample("local.txt"), sample("online.txt")};
    std::atomic<bool> online_requested{false};
};

static void CALLBACK fetch(const CF_CALLBACK_INFO* info, const CF_CALLBACK_PARAMETERS* request) {
    auto& files = *static_cast<Samples*>(info->CallbackContext);
    CF_OPERATION_INFO op{};
    op.StructSize = sizeof(op);
    op.Type = CF_OPERATION_TYPE_TRANSFER_DATA;
    op.ConnectionKey = info->ConnectionKey;
    op.TransferKey = info->TransferKey;
    op.RequestKey = info->RequestKey;
    CF_OPERATION_PARAMETERS data{};
    data.ParamSize = FIELD_OFFSET(CF_OPERATION_PARAMETERS, TransferData) + sizeof(data.TransferData);
    auto& part = data.TransferData;
    part.Offset = request->FetchData.RequiredFileOffset;
    part.Length = request->FetchData.RequiredLength;
    const auto start = part.Offset.QuadPart;
    const auto count = part.Length.QuadPart;
    const auto id = info->FileIdentityLength == 1
        ? *static_cast<const unsigned char*>(info->FileIdentity) : 255;
    if (id >= files.bytes.size() || start < 0 || count <= 0 ||
        start > static_cast<LONGLONG>(files.bytes[id].size()) - count) {
        part.CompletionStatus = static_cast<NTSTATUS>(0xC000000D); // STATUS_INVALID_PARAMETER
    } else {
        part.Buffer = files.bytes[id].data() + start;
        if (id == 1) files.online_requested = true;
    }
    const HRESULT result = CfExecute(&op, &data);
    printf("FETCH_DATA sample=%u offset=%lld length=%lld result=%#lx\n",
           static_cast<unsigned>(id), start, count, static_cast<unsigned long>(result));
    fflush(stdout);
}

static void create(const fs::path& parent, const wchar_t* name, unsigned char id, size_t bytes = 0) {
    CF_PLACEHOLDER_CREATE_INFO entry{};
    entry.RelativeFileName = name;
    entry.FileIdentity = &id;
    entry.FileIdentityLength = sizeof(id);
    entry.FsMetadata.BasicInfo.FileAttributes = bytes ? FILE_ATTRIBUTE_NORMAL : FILE_ATTRIBUTE_DIRECTORY;
    entry.FsMetadata.FileSize.QuadPart = bytes;
    entry.Flags = CF_PLACEHOLDER_CREATE_FLAG_MARK_IN_SYNC;
    if (!bytes) entry.Flags |= CF_PLACEHOLDER_CREATE_FLAG_DISABLE_ON_DEMAND_POPULATION;
    check(CfCreatePlaceholders(parent.c_str(), &entry, 1, CF_CREATE_FLAG_STOP_ON_ERROR, nullptr),
          "CfCreatePlaceholders");
    check(entry.Result, "placeholder");
}

static void hydrate_local(const std::string& expected) {
    HANDLE h = CreateFileW(L"local.txt", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE |
                           FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) throw std::runtime_error("open local");
    std::string data(expected.size(), '\0');
    DWORD count = 0;
    const BOOL read = ReadFile(h, data.data(), static_cast<DWORD>(data.size()), &count, nullptr);
    CloseHandle(h);
    if (!read || data != expected) throw std::runtime_error("hydrate local");
}

static int run(Samples& files, const fs::path& test, const std::wstring& mode) {
    constexpr auto folder = L"rd-drop-test-fixture";
    create(fs::current_path(), folder, 2);
    fs::current_path(folder);
    create(fs::current_path(), L"local.txt", 0, files.bytes[0].size());
    create(fs::current_path(), L"online.txt", 1, files.bytes[1].size());
    hydrate_local(files.bytes[0]);
    if (files.online_requested) throw std::runtime_error("online hydrated before test");
    const auto status = _wspawnl(_P_WAIT, test.c_str(), test.c_str(), L"--ignored",
                                 L"--exact", mode.c_str(), L"--nocapture", nullptr);
    const bool expected = mode != L"downloaded";
    if (!status && files.online_requested != expected) {
        throw std::runtime_error("unexpected hydration");
    }
    return status == 0 ? 0 : 1;
}

static void register_root(const fs::path& root) {
    CF_SYNC_REGISTRATION reg{};
    reg.StructSize = sizeof(reg);
    reg.ProviderName = L"File drop E2E";
    reg.ProviderVersion = L"1.0";
    CF_SYNC_POLICIES policy{};
    policy.StructSize = sizeof(policy);
    policy.Hydration.Primary = CF_HYDRATION_POLICY_FULL;
    policy.Population.Primary = CF_POPULATION_POLICY_ALWAYS_FULL;
    check(CfRegisterSyncRoot(root.c_str(), &reg, &policy,
                             CF_REGISTER_FLAG_DISABLE_ON_DEMAND_POPULATION_ON_ROOT |
                             CF_REGISTER_FLAG_MARK_IN_SYNC_ON_ROOT), "CfRegisterSyncRoot");
}

int wmain(int argc, wchar_t** argv) {
    const auto root = fs::current_path();
    if (argc != 3 || !GetEnvironmentVariableW(L"GITHUB_ACTIONS", nullptr, 0) ||
        root.filename() != L"rd-cloud-root" || !fs::is_empty(root)) return 2;
    const auto test = fs::absolute(argv[1]);
    Samples files;
    const CF_CALLBACK_REGISTRATION callbacks[] = {
        {CF_CALLBACK_TYPE_FETCH_DATA, fetch}, CF_CALLBACK_REGISTRATION_END};
    CF_CONNECTION_KEY connection{};
    bool registered = false, connected = false;
    int result = 1;
    try {
        register_root(root);
        registered = true;
        check(CfConnectSyncRoot(root.c_str(), callbacks, &files, CF_CONNECT_FLAG_NONE, &connection),
              "CfConnectSyncRoot");
        connected = true;
        result = run(files, test, argv[2]);
    } catch (const std::exception& error) {
        printf("Cloud fixture failed: %s\n", error.what());
    }
    fs::current_path(root.parent_path());
    if (connected) check(CfDisconnectSyncRoot(connection), "CfDisconnectSyncRoot");
    if (registered) check(CfUnregisterSyncRoot(root.c_str()), "CfUnregisterSyncRoot");
    return result;
}
