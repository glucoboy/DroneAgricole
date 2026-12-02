#pragma once

#include <QJsonObject>

namespace d1 {

QJsonObject boundary();
QJsonObject verifyNativePair(const QJsonObject &build, const QJsonObject &reopen, const QString &entry);
void verifyDeterminism(const QJsonObject &first, const QJsonObject &second);

} // namespace d1
