#include "V3D1PrivateOutput.hpp"

#include "Files.hpp"
#include <QFile>
#include <cerrno>

#ifdef Q_OS_WIN
#include <aclapi.h>
#include <sddl.h>
#elif defined(Q_OS_LINUX)
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace d1 {
namespace {

using convergence::require;

#ifdef Q_OS_WIN

HANDLE holdDirectory(const QString &path)
{
    const auto name = QDir::toNativeSeparators(path).toStdWString();
    const auto handle = CreateFileW(name.c_str(), FILE_READ_ATTRIBUTES,
                                    FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                                    FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    require(handle != INVALID_HANDLE_VALUE, "D1_DIRECTORY_HANDLE_UNAVAILABLE: " + path);
    BY_HANDLE_FILE_INFORMATION info{};
    if (!GetFileInformationByHandle(handle, &info) || !(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)) {
        CloseHandle(handle);
        require(false, "D1_DIRECTORY_HANDLE_REDIRECTED: " + path);
    }
    return handle;
}

QByteArray currentUser()
{
    HANDLE token = nullptr;
    require(OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token), "D1_OWNER_TOKEN_UNAVAILABLE");
    DWORD length = 0;
    GetTokenInformation(token, TokenUser, nullptr, 0, &length);
    QByteArray data(length, Qt::Uninitialized);
    const auto queried = GetTokenInformation(token, TokenUser, data.data(), length, &length);
    CloseHandle(token);
    require(queried, "D1_OWNER_SID_UNAVAILABLE");
    return data;
}

void createPrivate(const QString &path, PSID owner)
{
    LPWSTR sid = nullptr;
    require(ConvertSidToStringSidW(owner, &sid), "D1_OWNER_SID_ENCODING_FAILED");
    const auto ownerString = QString::fromWCharArray(sid);
    LocalFree(sid);
    const auto sddl = ("O:" + ownerString + "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;" + ownerString + ')').toStdWString();
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    require(ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.c_str(), SDDL_REVISION_1,
                                                                  &descriptor, nullptr),
            "D1_PRIVATE_ACL_INVALID");
    SECURITY_ATTRIBUTES security{sizeof(SECURITY_ATTRIBUTES), descriptor, FALSE};
    const auto name = QDir::toNativeSeparators(path).toStdWString();
    const auto made = CreateDirectoryW(name.c_str(), &security);
    const auto result = GetLastError();
    LocalFree(descriptor);
    require(made || result == ERROR_ALREADY_EXISTS, "D1_PRIVATE_ROOT_CREATE_FAILED");
}

void checkPrivate(const QString &path, PSID user)
{
    auto name = QDir::toNativeSeparators(path).toStdWString();
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    PSID owner = nullptr;
    PACL acl = nullptr;
    const auto queried = GetNamedSecurityInfoW(name.data(), SE_FILE_OBJECT,
                                               OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                                               &owner, nullptr, &acl, nullptr, &descriptor);
    SECURITY_DESCRIPTOR_CONTROL control{};
    DWORD revision = 0;
    bool valid = queried == ERROR_SUCCESS && owner && acl && IsValidAcl(acl) && EqualSid(owner, user) &&
                 GetSecurityDescriptorControl(descriptor, &control, &revision) &&
                 (control & SE_DACL_PROTECTED) && acl->AceCount == 2;
    bool ownerAllowed = false;
    bool systemAllowed = false;
    if (valid) {
        for (DWORD i = 0; i < acl->AceCount; ++i) {
            void *raw = nullptr;
            if (!GetAce(acl, i, &raw)) {
                valid = false;
                break;
            }
            const auto *ace = static_cast<ACCESS_ALLOWED_ACE *>(raw);
            if (ace->Header.AceType != ACCESS_ALLOWED_ACE_TYPE ||
                ace->Header.AceFlags != (OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE) ||
                ace->Mask != FILE_ALL_ACCESS) {
                valid = false;
                break;
            }
            auto *sid = const_cast<DWORD *>(&ace->SidStart);
            ownerAllowed |= EqualSid(sid, user);
            systemAllowed |= IsWellKnownSid(sid, WinLocalSystemSid);
        }
    }
    LocalFree(descriptor);
    require(valid && ownerAllowed && systemAllowed, "D1_PRIVATE_ROOT_ACL_TOO_BROAD: " + path);
}

#endif

} // namespace

PrivateOutput::PrivateOutput(const QString &runtime, const QString &path)
{
#ifdef Q_OS_WIN
    runtime_ = holdDirectory(runtime);
    try {
        auto token = currentUser();
        const auto owner = reinterpret_cast<TOKEN_USER *>(token.data())->User.Sid;
        createPrivate(path, owner);
        output_ = holdDirectory(path);
        checkPrivate(path, owner);
    } catch (...) {
        if (output_ != INVALID_HANDLE_VALUE)
            CloseHandle(output_);
        CloseHandle(runtime_);
        throw;
    }
#elif defined(Q_OS_LINUX)
    const auto runtimeName = QFile::encodeName(runtime);
    struct stat runtimeInfo{};
    require(lstat(runtimeName.constData(), &runtimeInfo) == 0 && S_ISDIR(runtimeInfo.st_mode) &&
            runtimeInfo.st_uid == geteuid() && !(runtimeInfo.st_mode & (S_IWGRP | S_IWOTH)),
            "D1_RUNTIME_DIRECTORY_WRITABLE_BY_OTHERS");
    const auto name = QFile::encodeName(path);
    const auto made = mkdir(name.constData(), 0700);
    require(made == 0 || errno == EEXIST, "D1_PRIVATE_ROOT_CREATE_FAILED");
    struct stat info{};
    require(lstat(name.constData(), &info) == 0 && S_ISDIR(info.st_mode) && info.st_uid == geteuid() &&
            (info.st_mode & 0777) == 0700, "D1_PRIVATE_ROOT_ACL_TOO_BROAD: " + path);
#else
    require(false, "D1_PRIVATE_OUTPUT_NOT_SUPPORTED_ON_PLATFORM");
#endif
}

PrivateOutput::~PrivateOutput()
{
#ifdef Q_OS_WIN
    CloseHandle(output_);
    CloseHandle(runtime_);
#endif
}

} // namespace d1
