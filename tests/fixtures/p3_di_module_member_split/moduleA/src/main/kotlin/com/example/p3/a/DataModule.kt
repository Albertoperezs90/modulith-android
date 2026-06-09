package com.example.p3.a

import org.koin.core.annotation.Factory
import org.koin.core.annotation.Module

@Module
class DataModule {
    @Factory
    fun api(): Api = object : Api {}
}
