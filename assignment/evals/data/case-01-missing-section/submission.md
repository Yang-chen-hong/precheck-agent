# 数据库课程设计报告

## 需求分析

系统面向校园二手交易，功能需求有商品发布与搜索，非功能需求要求响应快、数据安全。

## 数据库设计

使用 user、item、order 三张表。user 存用户，item 存商品，order 存订单。

## 系统实现

发布商品时写入 item 表；搜索按标题模糊匹配；下单写 order 表。

## 参考文献

[1] 王珊. 数据库系统概论. 高等教育出版社, 2014.
[2] Date C J. An Introduction to Database Systems. Addison-Wesley, 2003.
