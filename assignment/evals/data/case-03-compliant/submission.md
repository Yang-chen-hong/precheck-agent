# 数据库课程设计报告

## 需求分析

本系统面向校园二手交易场景，功能需求包括商品发布、搜索、下单、评价四类；
非功能需求包括并发 100 用户时响应时间低于 2 秒、数据每日备份一次。

## 数据库设计

核心表为 user、item、order、review 四张表。user(id, name, campus) 存储用户；
item(id, seller_id, title, price, status) 存储商品；order(id, item_id, buyer_id, created_at)
记录订单；review(id, order_id, rating, comment) 记录评价。四张表通过外键关联，
item.seller_id 引用 user.id，order.item_id 引用 item.id。

## 系统实现

发布功能先写入 item 表再更新索引；搜索使用倒排索引按标题分词匹配；
下单在事务中同时写 order 并更新 item.status，避免超卖。

## 测试与结果分析

测试用例包括：并发下单 50 次无超卖；搜索关键词命中率 92%；
异常输入（价格为空）返回 400 而不写库。三类用例全部通过，平均响应 320 毫秒。

## 参考文献

[1] 王珊. 数据库系统概论. 高等教育出版社, 2014.
[2] Date C J. An Introduction to Database Systems. Addison-Wesley, 2003.
[3] 李强. 高并发场景下的库存一致性方案. 计算机应用, 2019.
