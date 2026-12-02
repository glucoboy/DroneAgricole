#pragma once

#include <QString>

#ifdef Q_OS_WIN
#include <qt_windows.h>
#endif

namespace d1 {

class PrivateOutput {
public:
    PrivateOutput(const QString &runtime, const QString &path);
    ~PrivateOutput();
    PrivateOutput(const PrivateOutput &) = delete;
    PrivateOutput &operator=(const PrivateOutput &) = delete;

private:
#ifdef Q_OS_WIN
    HANDLE runtime_ = INVALID_HANDLE_VALUE;
    HANDLE output_ = INVALID_HANDLE_VALUE;
#endif
};

} // namespace d1
