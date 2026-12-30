select
    sum("Shop_orders_Orders".amount) as total_amount,
    "Shop_products".category,
    count(*) as row_count
from {{ ref('Shop_orders_Orders') }} as "Shop_orders_Orders"
left join {{ ref('Shop_products') }} as "Shop_products"
    on "Shop_orders_Orders".sku = "Shop_products".sku
where lower(trim("Shop_orders_Orders".status)) = 'shipped'
group by 2
