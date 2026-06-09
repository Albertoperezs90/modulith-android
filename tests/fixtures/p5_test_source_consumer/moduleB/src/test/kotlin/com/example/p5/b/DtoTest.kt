package com.example.p5.b

import com.example.p5.a.Dto
import org.junit.Test

class DtoTest {
    @Test fun makes() { val sut = Dto(0); check(sut.x == 0) }
}
