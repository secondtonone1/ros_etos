#pragma once

// C++ 侧手工拼 JSON 的转义工具。
//
// 为什么需要它：事件详情、报告里的错误信息都来自"自由文本"
// （技能抛的异常、外部服务返回的原因）。把自由文本直接拼进 JSON 字符串，
// 只要里面有一个引号、反斜杠或控制字符，产出的就不是合法 JSON，
// 下游解析器直接报错，而且这类问题往往只在特定输入下才出现。
//
// 这里放在 etos_interfaces 里，是因为所有 C++ 包都已经依赖它，
// 不用为此新增一个工具包。
//
// 引用方式：依赖方只拿到 `<install>/include/etos_interfaces` 这一个 include 路径
// （rosidl 生成头文件的惯例），因此**用短形式** `#include "etos_json.hpp"`，
// 写成 `etos_interfaces/etos_json.hpp` 反而找不到。

#include <string>

namespace etos_interfaces {
namespace json {

/// 把一个 UTF-8 字符串转义成可安全放进 JSON 双引号里的内容。
/// 说明：不做 Unicode 归一化，只处理 JSON 必须转义的字符。
inline std::string escape(const std::string & in) {
  std::string out;
  out.reserve(in.size() + 8);
  for (const char c : in) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      default:
        // 0x00-0x1F 必须转义成 \u00XX
        if (static_cast<unsigned char>(c) < 0x20) {
          static const char * hex = "0123456789abcdef";
          out += "\\u00";
          out.push_back(hex[(static_cast<unsigned char>(c) >> 4) & 0xF]);
          out.push_back(hex[static_cast<unsigned char>(c) & 0xF]);
        } else {
          out.push_back(c);
        }
    }
  }
  return out;
}

/// 直接把值包成 "..." 的字面量，省掉手写引号。
inline std::string quote(const std::string & in) { return "\"" + escape(in) + "\""; }

/// 历史名字：早期调度器/执行器各自实现了一份 jq()，现在统一到这里。
inline std::string jq(const std::string & in) { return quote(in); }

}  // namespace json
}  // namespace etos_interfaces
